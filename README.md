# Chess Coach Board

[![CI](https://github.com/J-TKim/chess-coach-board/actions/workflows/ci.yml/badge.svg)](https://github.com/J-TKim/chess-coach-board/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Website](https://img.shields.io/badge/Website-j--tkim.github.io-2ea44f)](https://j-tkim.github.io/chess-coach-board/)

Based on [Tintin's AI Chess Analysis](https://github.com/Chess-analysis-mcp/tintins-chess-analysis) by Dmitri Demler (MIT).

A chess coach you can actually **talk to**, and one that **doesn't make things up**. Ask why a move
was a mistake or what you should have played, and get a straight answer **in words**, grounded in
real **Stockfish** lines instead of guessed. Under the hood it reviews your game with the engine and
finds exactly where you went wrong; the difference is it then explains it. Works with games from
**anywhere** (Lichess, Chess.com, or any PGN you can paste). Both Lichess and Chess.com games can
be fetched by username, your latest game auto-loads on launch, and new **Chess.com games sync
automatically** into your history. Lichess players get a few extras. It runs two ways: from the **Claude Code
terminal** (as an MCP server) and as an **interactive web board** that share one engine and one
analysis, so they never disagree.

It has **two modes**, side by side in the same board:

- **Analyze** your games: the full-game review described above.
- **Puzzles**: a built-in tactics trainer with a faithful **Glicko-2** rating, a timed **Storm**
  rush, and, uniquely, an AI coach that **teaches the pattern** behind each solution. It can also
  turn your **own past blunders** into practice puzzles. See [Puzzle trainer](#puzzle-trainer).

![The Chess Coach Board: the board with played, best, and refutation arrows, an eval bar, a win graph, the mistake list, the AI coach, and the Games panel](docs/screenshots/chess_new_pipeline.png)

> **Requires a Claude subscription** *(or a local model)***.** The AI-coach explanations and chat,
> the whole "explained in words" part, run on **headless `claude`, using your existing
> Claude subscription** (no API key, no per-token billing). You need the [`claude`
> CLI](https://docs.claude.com/en/docs/claude-code/overview) installed and logged in
> (`claude login`). Prefer your own model? You can instead point the AI coach at a **local model**
> (Ollama, LM Studio, …) or **any OpenAI-compatible provider** (with its API key), and use no Claude
> account at all; see
> [Run the AI on your own model](#run-the-ai-on-your-own-model-instead-of-claude). Either way, the
> engine review itself (mistake list, eval bar, win graph, arrows) works without any of it.

> **New here? Pick your goal:**
> - 🎯 **I just want to review my games (and train puzzles)** → [get the app](#-i-just-want-to-review-my-games) (download on Mac, or double-click the launcher on Windows/Linux; it sets itself up).
> - 🤖 **I want chess analysis inside Claude Code** → [run the installer](#-i-want-it-inside-claude-code).
> - 🌐 **I just want to see what it looks like** → [the project website](https://j-tkim.github.io/chess-coach-board/) (screenshots, a tour of both modes, and the download button).

---

## Features

- **Full-game review** → an ordered list of your inaccuracies / mistakes / blunders with per-side
  accuracy, using Lichess-style win%-drop thresholds.
- **Explanations in words.** Every flagged move gets a concrete, engine-grounded comment (the
  better move, its line, and how your move gets punished). No guessing: it's built from the engine
  sweep.
- **Interactive board** (chessground): replay each mistake, try your own moves, free-explore down
  any line.
- **Eval bar + Lichess-style win graph** that orient to the side you're reviewing (black-on-bottom
  when you played black). Click the graph or use ← / → to scrub the whole game.
- **Move arrows:** gray = the move you played, green = engine best moves (live **multi-PV** with
  **progressive deepening**, thicker arrow = better move), red = the refutation of a move you try and yellow = threats (toggle **Show threats** or press `t`) to show what the opponent is threatening to play next.
- **Chess.com auto-sync.** If your Chess.com username is set, your latest games will be fetched
 and analyzed (alternatively you can use the ⟳ Sync button on the Chess.com tab).
- **Insights panel.** Recurring themes and stats aggregated across every analyzed game in a chosen
  period (today / past 7 days / past 30 days / all time) and time class (rapid, blitz, … or all).
  Insights include record, average accuracy, your costliest mistake themes (each with its win% cost
  per game, n and 95% CI), weakest phase, and most-played openings. **What costs you most** ranks the
  top 5 levels of any factor you pick (mistake type and sub-type, time spent, phase, opening, colour,
  thrown wins, your game number in a session, the previous game's result, the hour, the opponent's
  rating), and **Opening leaks and weakest branches** lists the positions you keep going wrong in;
  click a row to open that position in its game.
- **Coach, the in-browser AI coach.** A "why? / what now?" chat powered by headless `claude -p`
  (your Claude subscription), fed pre-computed engine facts so answers are grounded, not estimated.
- **Move notes.** On any of your own moves, write down why you played it. **Check my reasoning** has
  Coach check the reason against the engine's line facts and name which steps of your own checklist
  it covered or skipped. See [Move notes](#move-notes-and-check-my-reasoning).
- **Cross-game history + coaching profile.** Every reviewed game is saved locally, each flagged move
  tagged from the engine's own lines (hung piece, walked into a fork, missed tactic, allowed mate,
  time trouble…), and rolled up into a per-player profile. With **"Personalize AI coach with my history"** on (in **⚙ Settings**),
  Claude can draw on your recurring patterns, but only when they actually bear on the position at hand.
- **Puzzle trainer.** A second mode alongside Analyze: solve tactical puzzles with a faithful
  **Glicko-2** rating, a timed **Storm** rush, a **daily streak**, and a **"train my weaknesses"**
  filter that biases selection toward the motifs you miss most. Unlike a bare puzzle site, the AI
  coach **explains the motif** behind each solution, and you can practice **your own past blunders**
  as engine-checked puzzles. See [Puzzle trainer](#puzzle-trainer).
- **Fully offline board.** The board (chessground + chess.js) is **vendored**, not loaded from a
  CDN, so it renders with zero network. Only the optional extras (Lichess/Chess.com fetch, puzzle
  downloads, the AI coach, update checks) reach the network, and each is individually disablable.

---

## How it works

One Python process holds one Stockfish engine pool and one in-memory review session. The MCP server
(for Claude Code) and the FastAPI web server run in that **same process** and share the session, so
the terminal and the board are always looking at the same analysis.

<p align="center">
  <img src="docs/chess_mcp_architecture.svg" alt="Architecture: Claude Code (terminal) and a browser board both connect into one Python process holding an MCP server, a shared Stockfish engine + session core, and a FastAPI web server; the backend shells out to headless claude -p for in-browser chat." width="660">
</p>

The browser's "why?" chat is the only part that reaches outside the process: the FastAPI backend
shells out to headless `claude -p` (your subscription). 

---

## Installation

Two ways to use it (the goal-picker links at the top jump straight there). Either way you need
**nothing installed first**, no Python and no Stockfish: the app/installer fetches everything, using
[uv](https://docs.astral.sh/uv/) to download a compatible Python for you.

### 🎯 I just want to review my games

Zero terminal required. Open the app and it brings up a chess board in your browser, ready to
review a game from **any source**: paste or upload a PGN, or, if you
play on **Lichess** or **Chess.com**, just give it your username and it loads your recent games for you.

<a id="review-mac"></a>
**macOS: the app.** Download the zip from the
[Releases page](https://github.com/J-TKim/chess-coach-board/releases). Unzipping it
gives you **`Chess Coach Board.app`**. Drag that into **Applications**, and open it.

- **First open:** it's unsigned, so macOS blocks it once. Double-click it (you'll get a "cannot
  verify" / "blocked" message, click **Done**), then go to **System Settings → Privacy &
  Security**, scroll down to the message about the app, and click **Open Anyway → Open**. You only
  do this once. *(On older macOS you can instead right-click the app → **Open** → **Open**.)*
- The app installs Stockfish + its Python env on first run (needs internet once), then opens the
  board. Its environment and your games/settings live in
  `~/Library/Application Support/Chess Coach Board/`, **outside** the app, so your data
  survives updates. Setup problems show in a dialog; logs go to that folder's `launch.log`.

<a id="review-windows-linux"></a>
**Windows / Linux: the double-click launcher.** Three steps, no terminal, no GitHub account needed.

**Step 1: download the project as a ZIP.** On this project's GitHub page, scroll to the **top**,
click the green **`< > Code`** button, and choose **Download ZIP** (see the circled buttons below).

<p align="center">
  <img src="docs/screenshots/install_image.png" alt="On the GitHub page, click the green 'Code' button near the top right, then 'Download ZIP'." width="560">
</p>

**Step 2: unzip it.** Double-click the downloaded `.zip` to extract it. You'll get a folder named
something like **`chess-coach-board`**; open it. (On Windows, if it opens "inside" the zip
first, drag the folder out to your Desktop, or right-click the zip → **Extract All**.)

**Step 3: double-click the launcher** inside that folder:

- **Windows:** **`Chess Coach Board.bat`** (if SmartScreen warns: **More info → Run anyway**)
- **Linux:** **`Chess Coach Board.command`**

The **first launch** installs everything (uv + Stockfish + the env) and can take a couple of
minutes; a loading page opens in your browser while it works. Every launch after opens straight to
the board.

**Once the board is open (any platform), load a game from wherever you play**, via the **Games**
panel (☰), which has four tabs:

- **Paste PGN**: works for *everyone*. Paste any PGN, or **Upload .pgn** a file (e.g. a Chess.com
  export of one *or many* games), pick your side, and click **Analyze**; all games land in **My
  games**. This is the universal path, no account of any kind needed.
- **Lichess**: type any handle to fetch that player's recent games,
  and click **"Set as my account"** to make it yours: that drives **My games**, your coaching
  profile, and (in the app) auto-loading your latest game on launch.
- **Chess.com**: Enter any chess.com username to fetch that player's recent games, or press 
  **⟳ Sync new games** to retrieve any new games of your own if your Chess.com username is set.
- **My games**: your previously-analyzed games, to reopen instantly.

Your account/username is set under **⚙ Settings → Your username** (or the Lichess panel's button)
and saved server-side, so it's the same everywhere. **To quit:** just close the browser tab; the
server stops a few seconds later (and the launcher's terminal window closes itself).

### 🤖 I want it inside Claude Code

Run the one-command installer from the repo root, then reload Claude Code; the `chess` MCP server
is already registered in `.mcp.json` (no path editing; it runs via `uv`, which is machine-independent).

```bash
# macOS / Linux
./install.sh
```

```powershell
# Windows (PowerShell)
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

The script is safe to re-run (each step is skipped if already done), prompts for your username, and
finishes with a self-check you can re-run any time:

```bash
uv run python -m server.doctor
```

Then open Claude Code in this folder, paste a PGN, and say *"analyze this game."* You also get the
web board for free; see [Usage](#usage).

<details>
<summary>Advanced: build the macOS .app yourself, or skip uv</summary>

**Build the `.app` from source** (instead of downloading it); produces the same bundle the
Releases page ships:

```bash
./scripts/build_app.sh        # → Chess Coach Board.app (in the repo root)
```

Drag it into **/Applications** and open it (first time, unsigned: double-click, then **System
Settings → Privacy & Security → Open Anyway**). The bundle is
immutable at runtime; its Python env + your data live under
`~/Library/Application Support/Chess Coach Board/`. To customise the icon, replace
`assets/app_icon.png` (1024×1024) or drop an `assets/AppIcon.icns`, then rebuild. It still needs the
network on first run and the `claude` CLI for the in-browser chat.

**Skip uv (plain venv / conda).** The project is a standard `pyproject.toml`, so any Python 3.11+
environment works:

```bash
python3.11 -m venv .venv && source .venv/bin/activate   # or conda
pip install -r requirements.txt
```

Then in `.mcp.json` set `"command"` to that interpreter's absolute path (e.g.
`/abs/path/.venv/bin/python`) and `"args"` to `["-m", "server.mcp_server"]`, and run scripts with
that interpreter instead of `uv run python`.

</details>

### Prerequisites (what the app/installer handles for you)

- **Stockfish** is installed for you (via `brew` / `apt` / `winget`, or a direct download of the
  official build) and auto-detected, so no path setup is needed; set `STOCKFISH_PATH` only to force
  a custom build.
- **Internet** is needed for first-time setup only (Python, Stockfish, and the puzzle set). After
  that the board runs fully offline: chessground and chess.js are vendored, with no build step or CDN.
- **The `claude` CLI + a Claude subscription** power the AI coach and chat, on your existing
  subscription (no API key, no per-token billing), or use
  [your own model](#run-the-ai-on-your-own-model-instead-of-claude) instead (local, or any
  OpenAI-compatible provider). The engine review works
  without either; only the plain-English explanations need it.

---

## Usage

### Option A: the web board (no Claude Code required)

The quickest way to review a game. Pass a PGN file and which color you played:

```bash
uv run python scripts/run_web.py example_pgns/game1.pgn white
```

It analyzes the game (~20 to 45s depending on length), opens your browser to
`http://127.0.0.1:8765`, and you can:

1. Click a mistake in the sidebar → the board jumps to that position (gray arrow = the move you
   played) and a written explanation appears.
2. Drag a piece to try a better move → eval bar + a verdict update; a red arrow shows the
   refutation if it's bad.
3. Toggle **Show best move** to see the engine's top move(s) as green arrows that sharpen as the
   search deepens.
4. Scrub the whole game with ← / → or by clicking the win graph; **Back** undoes one ply when
   you're exploring a line.
5. Ask **"why is this bad?"** or **"what should I do here?"** in the chat panel.

The third argument is your color: `white`, `black`, or `auto` (infer from the PGN headers).

**Browse & reopen past games (the Games panel).** A collapsible third column (toggle with the **☰
Games** button) lists games you can open in the board. The panel has five tabs: **My games**
(your previously-analyzed local games), **Lichess**, **Chess.com**, **Paste PGN**, and **Cloud
(Supabase)** (your analyzed games stored in Supabase, see [Cloud games](#cloud-games-supabase)). In
**Paste PGN**, paste a PGN from anywhere, pick which color you played (or leave it on *auto*), and
click **Analyze**. 
Click any game (or paste PGN data) and the board opens **immediately**; you can step through 
the moves with ← / → while the engine analysis runs in the background; the eval bar, win graph, 
mistake list, comments, and best-move arrows fill in as soon as it finishes.

**Bulk-analyze a Chess.com export (multiple games at once).** Chess.com lets you download many
games as a single PGN file. In the **Paste PGN** tab, hit **Upload .pgn** (or paste the file's
contents); the app detects all the games, analyzes them one-by-one in the background (showing
"Game *k* of *N*"), and files every one under **My games**. It figures out which handle is *you*
(the player present in all the games) automatically; if it can't, type your username in the
optional box. Once a handle is recognized this way it's remembered, so future games from that
account (Chess.com *or* Lichess) fold into the same history and coaching profile.

### Option B: from the Claude Code terminal (MCP)

With the server registered in `.mcp.json`, open Claude Code in this directory (reload so it picks
up the `chess` server), then:

1. Paste a PGN and say *"analyze this game"* → Claude calls `mcp__chess__analyze_game`, narrates the
   mistakes, and gives you the board URL.
2. Ask *"why was move 4 bad?"* → Claude calls `mcp__chess__get_engine_line` and explains using the
   returned best line + refutation.

Tools exposed: `mcp__chess__analyze_game`, `mcp__chess__fetch_games`, `mcp__chess__fetch_game`,
`mcp__chess__get_engine_line`, `mcp__chess__goto_mistake`, `mcp__chess__get_player_profile` (your
cross-game coaching profile, see below), `mcp__chess__get_move_notes` (your
[move notes](#move-notes-and-check-my-reasoning) with Coach's checked feedback), and the
puzzle-trainer pair `mcp__chess__next_puzzle` /
`mcp__chess__solve_puzzle` (drive the same puzzle session as the board; see
[Puzzle trainer](#puzzle-trainer)).

#### Example (terminal)

> **You:** *(paste PGN)* analyze this as white
>
> **Claude:** Your accuracy: 92.7%, a clean game. 3 flagged moments…
> 1. **Move 4: Nf3** was the big one. After 3…Nd4?? the crushing reply was **4. c3!**, kicking the
>    knight with nowhere to go (~+3.7). Instead 4. Nf3 invited 4…Nxf3+ and dropped to roughly equal.
> 2. **Move 10: Qf3** (a mistake, but you were already winning)…
>
> 📊 Open the interactive board: http://127.0.0.1:8765

### Coach, the in-browser AI coach

**Coach** is the chat panel: it answers position-aware questions using your Claude subscription.
Each question is handed the **current board** (for *"what should I do here?"*) and the **move in
question** (for *"why is this bad?"*), each with pre-computed Stockfish facts, so Coach reasons
from real lines. Follow-up questions remember the conversation.

The puzzle explanations, the Storm recap, the AI game summary and
[Check my reasoning](#move-notes-and-check-my-reasoning) run `claude -p` in safe mode
(`--safe-mode`): they keep your login and model but load none of your own Claude Code setup
(CLAUDE.md files, memory, hooks, skills, plugins), so your setup doesn't change their answers. The
chat keeps your setup, because safe mode would also drop the chess tools it uses.

### Move notes and "Check my reasoning"

Under a move's comment, on any of your own moves, the board asks **"Why did you play this?"**

- **Line facts** show with it: the engine's best line and the line after your move, with your
  material after each move (click a move to see the position; the evals fill in as you step), and one
  computed **why**: a mate threat in the line, the material it wins or loses, a trade the reply
  forces, or else the mistake's tag. A move you try on the board gets the same facts under its
  verdict. Flagged mistakes need no engine for this; other moves take one engine call.
- **Check my reasoning** saves your note, then Coach checks it against those facts, the lines you
  tried from that position, up to two moves the note names, and the squares it names. Coach answers
  in the note's language and may only name moves and squares that are in the facts: anything else
  gets one retry, and a second miss isn't saved (your note always is). Ask Coach a follow-up in the
  chat right after a check and it continues from the feedback.
- **Your checklist.** With a `principles.json` in your data folder, the feedback ends with the
  checklist steps the reason covered or skipped:

  ```json
  {"principles": [{"id": "safe-move", "name": "Safe move",
    "rule": "Before you move, check that none of your pieces can be taken for free",
    "sources": [{"title": "A video or a book chapter", "url": null}],
    "studied_on": "2026-01-05", "detector": "safe_move", "status": "auto"}]}
  ```

  `status` is `auto`, with a `detector` named in `server/insights/principles.py`, or `manual`, with
  any `detector` text or `null`. A file with problems is reported in the note box, and the check then
  runs without tags.
- Notes and their feedback are kept in `notes.jsonl` in your data folder (an edit adds a version;
  the latest wins), and Claude Code reads them with `mcp__chess__get_move_notes`.

### Run the AI on your own model (instead of Claude)

The chat and AI coach can run on a model of your choosing instead of your Claude subscription, with
no Claude account or `claude` CLI at all. Anything exposing an OpenAI-compatible
`/v1/chat/completions` endpoint works, whether it runs on your own machine
([Ollama](https://ollama.com), LM Studio, llama.cpp, a [LiteLLM](https://github.com/BerriAI/litellm)
proxy) or is a hosted provider (OpenRouter, Groq, Together, DeepSeek, Mistral, Azure OpenAI, …).

Everything lives in **⚙ Settings → Advanced → Local or custom AI model**:

- **Any local server (one click):** start it and load a model (Ollama: `ollama pull
  qwen2.5-coder`), then click **Detect models**, pick a model, and **Save**. Detection understands
  both listing styles, so Ollama, LM Studio, llama.cpp and a LiteLLM proxy all work. If your server
  is not on Ollama's default port, type its **URL** first and then click Detect.
- **By hand:** fill in the server **URL** (e.g. `http://localhost:1234/v1` for LM Studio) and the
  **Model** name. Leave **API key** empty; local servers do not want one.
- **A hosted provider:** fill in its **URL** and **Model**, and paste its **API key**. The key is
  sent as `Authorization: Bearer <key>`, which is what almost every provider expects, so no gateway
  in front of it is needed. Azure OpenAI is auto-detected and gets its own `api-key` header instead.
  If a provider uses some other header, pick it under **Send key as** (or set
  `CHESS_LOCAL_LLM_API_KEY_HEADER` to the literal header name, e.g. `X-Api-Key`).

Clear the **URL** to switch back to Claude. The key is stored in `settings.json` under your data
directory, and is never sent to other devices that open the board over your network.

Quality depends on the model you point at, and the Stockfish analysis stays local either way. The
terminal MCP workflow still uses Claude; this covers the in-browser chat and coach summary.

### Use an Anthropic API key instead of a Claude subscription

Also in **⚙ Settings → Engine & AI**, under **Claude API key**. Paste a key from
`console.anthropic.com` and the chat and coach run on the Anthropic API directly, with no `claude`
CLI and no login. Pick the model from the dropdown (Opus 5, Sonnet 5 or Haiku 4.5, with prices
shown); Opus 5 is the default.

This **bills your Anthropic account per token**, so it is not the cheap path: if you have a Claude
subscription, the default `claude` CLI already covers the AI at no extra cost. The key is worth it
only if you would rather pay per use than hold a subscription. A settings line always tells you
which backend is active, and a custom model URL takes precedence over the key if you set both.

Both this key and the custom-model key are stored on the computer running the app, in a
`settings.json` that is written owner-only, and neither is ever sent to a phone or any other device
that opens the board over your network.

---

## Puzzle trainer

A **tactics trainer** built into the same board. Flip the header switch from **Analyze** to
**Puzzles** and the whole workspace collapses to a calm, board-first solve layout: one big board,
one clear prompt, and a slim rail.

![Puzzle mode: a tactics position with the Solve / Storm switch, the Tactics / From your games source toggle, a "train my weaknesses" filter, easier/harder controls, the daily-streak flame, and the AI coach explaining why the tempting captures fail](docs/screenshots/puzzle_img1_chess.png)

- **Rated tactics with real Glicko-2.** Puzzles come from the CC0 **Lichess puzzle database**,
  sliced into rating-banded, theme-stratified shards. Each solve or miss moves your rating with a
  faithful **Glicko-2** update (the same system Lichess uses), and a quiet rating curve tracks your
  progress. A per-user seed means two players of the same rating get different, non-repeating
  streams from identical files. After a wrong move the puzzle stays open and gives one clue, such as
  "a check that wins a rook".
- **The AI coach teaches the pattern.** Press **✨ Explain why** and the coach names the motif and
  walks the forced line, grounded in the puzzle's verified solution and its theme tags. On a miss it
  first shows concretely **why your move failed** (the engine refutation), then teaches the winning
  idea. This is the part a bare puzzle site can't do.
- **"From your games" mistake puzzles.** A second source resurfaces positions where **you actually
  blundered** in a past game as practice. These are engine-checked (any move that holds the eval is
  accepted, so positional spots allow several answers), badged with the matchup and date, and carry
  a **"replay in the full game"** link back to the review board. They stay **unrated** so your own
  losses never pollute the Glicko score, and space themselves out Anki-style as you get them right.
  New ones start with the games of the last 7 days. In the **Openings** tab,
  **Practise N positions** under a line opens only the mistakes from your rapid
  games that began with those moves (up to move 12, at most 20 at a time).
- **Train my weaknesses.** A toggle that biases puzzle selection toward the motifs your coaching
  profile says you miss most (forks, back-rank, loose conversion…), closing the loop between the
  games you played and the puzzles you drill.
- **Storm (timed rush).** A **⚡ Storm** sub-mode: solve as many as you can before the clock runs
  out, with a combo counter, bonus time for streaks, and a saved high score. Unrated by design, so
  it never touches your Glicko rating.
- **Flow-state extras.** A **daily streak** (any puzzle attempt, drill answer or Storm start counts,
  with days starting at 3 AM local time), optional
  **auto-advance** to the next puzzle after a solve, and green/yellow/red square-blink feedback.
  All configurable under **⚙ Settings → Puzzles**.

Everything degrades gracefully: the first puzzle serves instantly from a small vendored offline
baseline while the full set (~16 MB) downloads in the background; with no engine, only the static
tactics track shows; with no `claude`/local model, you still solve, just without the written
explanation. Puzzles are drivable from Claude Code too via the `mcp__chess__next_puzzle` /
`mcp__chess__solve_puzzle` tools, which share the same session as the board.

---

## Game history & coaching profile

Every game you review is **saved locally** so the tool can learn your recurring weaknesses over
time. This is best-effort and fully local: history can never break a review, and nothing leaves
your machine (the chat is the only outbound call, and your profile is only attached to it when you
opt in).

- **What's saved.** One compact record per reviewed game, in a per-user app-data folder shared by
  Claude Code and the app. Re-analyzing a game supersedes the old record rather than duplicating it.
- **Mistake tags.** Each flagged mistake gets one engine-confirmed tag, read from the engine lines the
  review already computed (no extra engine time): `allowed_mate`, `allowed_fork`, `hung_piece`,
  `missed_tactic` (with its kind: mate, fork, pin, discovery, capture…), `delayed_material`,
  `king_safety`, or a "no tactical motif" bucket for opening, positional and endgame slips. The quick
  static motifs are kept too, as a fallback for games recorded without engine tags (older records:
  run `retag` to add the tags from their cached reviews).
- **Recurring themes, ranked by cost.** Tactical themes are ranked by the win% they cost you per game,
  and every line shows its n (moves and games), its window and a 95% bootstrap interval, or "not
  enough data" below 5 games or 30 moves. The "no tactical motif" and time-trouble lines are shown
  beside the ranking. The end-of-game summary calls a theme recurring only when it ranks in your top 5
  over your recent games, not counting the game you're looking at.
- **One save path.** Every way a game gets analyzed (the board, a multi-game upload, Claude Code's
  `analyze_game`, and `scripts/run_web.py` with a PGN) saves the review to the analysis cache and the
  history the same way, and so does opening a stored analysis from the Cloud tab. A game from a
  multi-game upload is saved as soon as its analysis finishes, even if you opened another game
  meanwhile.
- **Game-mode aware.** Games are tagged bullet / blitz / rapid / classical, and the flagging
  thresholds scale by mode and by your skill level, so a bullet blunder is judged more leniently
  than a classical one.
- **Coaching profile.** A hybrid of a `recent` sliding window (so fixed weaknesses fade) and a
  `lifetime` view, with an "improving / slipping" trend. Available in the terminal via
  `mcp__chess__get_player_profile`, or fed to the board's chat.
- **Personalized chat.** The **"Personalize AI coach with my history"** setting (on by default) lets
  Claude connect the position to your recurring patterns, subtly, only when it sharpens the answer.

### Command-line tools (`python -m server.insights`)

These tools use the board's history and analysis cache. A run that
changes your history must name its data folder with `--data-dir`, and writing the board's own data
folder also needs `--yes`, so a forgotten setting can never touch your real history:

```bash
DATA="<your data folder>"   # shown under ⚙ Settings → About
uv run python -m server.insights retag --dry-run --data-dir "$DATA"    # count what would change
uv run python -m server.insights retag --data-dir "$DATA" --yes        # store engine tags on older records
uv run python -m server.insights retag --dry-run --data-dir "$DATA" --last-games 60   # tag counts, last 60 rapid games
uv run python -m server.insights import-review-cache <folder> --data-dir "$DATA" --yes   # import {game, session} JSON files
uv run python -m server.insights sync --dry-run --data-dir "$DATA"   # preview new Chess.com games
CHESS_ENGINE_THREADS=1 uv run python -m server.insights sync --data-dir "$DATA" --yes   # analyse them on AC power
uv run python -m server.insights explain --fen "<FEN>" e4 e5    # what each move does (piece, purpose)
uv run python -m server.insights build                          # the importance table of your rapid games
uv run python -m server.insights build --time-class blitz --last-games 60   # any filter, its own folder
```

Whenever `retag`, `import-review-cache` or `sync` backs up `history/games.jsonl`, the newest 7 backups are kept.
If the clock moves back, the new copy is kept along with the six other copies with the latest filename timestamps.

- `retag` rewrites `history/games.jsonl` atomically, after copying it to a timestamped
  `games.jsonl.<time>.bak`. Records without a cached review keep their static motifs. The filter flags
  (`--last-games`, `--days`, `--since`, `--until`, `--time-class` (rapid by default), `--time-control`,
  `--color`, `--opening`, `--line`) only choose the games the printed counts cover.
- `import-review-cache` copies the history to a timestamped `.bak` before appending, takes rapid games
  unless you pass `--time-class` (`blitz`, …, or `all`), skips games already in your history (run
  `retag` for those), never replaces a cache entry, and stops if the import would push older reviews
  out of the cache (`CHESS_ANALYSIS_CACHE_MAX`).
- `sync` checks the configured Chess.com user's newest 15 rapid games. Choose another window with
  `--max N`, another time class with `--time-class` (`all` includes every class), or another player
  with `--user NAME`. For games already in history by URL or by moves and reviewed side, sync fills
  missing Chess.com metadata, including accuracies that became available after the original review.
  It also fills a missing coach summary from the board's cached review when that review yields text.
  After analysing the new games, sync rereads history and checks both the stored PGN and the cached
  review against the archive. It ignores formatting differences. If the archive PGN fails to parse,
  sync lists the game in `archive_unparsable` and still fills missing metadata and coach text.
  If either stored copy fails to parse, has different mainline moves, or conflicts with a known
  archive value for time control, player names or ratings, result, variant, or starting position
  (`SetUp` or `FEN`), sync lists the game in `pgn_mismatch` and skips it. If the archive supplies
  one of those values and a stored copy has a missing tag or a placeholder, sync leaves that PGN
  untouched. Metadata and coach fills still run when there is no mismatch. For changes to other
  headers or per-ply clock values, sync repairs each affected copy, refreshes its clock fields and history mistake
  time motifs where applicable, and preserves evaluations. The JSON summary lists repaired Chess.com
  game IDs in `pgn_repaired` after any cache update passes a read-back check. Sync omits empty lists.
  Sync backs up history when a record changes and counts that record once in `filled`. A cache-only
  repair leaves history and its backups untouched. A dry run previews the lists and reports the
  history count in `would_fill`.
  A real run checks the cache limit, analyses the new games oldest first, and prints a JSON summary.
  It uses at most two engines with one thread each and requires AC power by default.
  To analyse a single game on battery, pass `--allow-battery` with the required `--max 1`.
  Scheduled nightly runs omit `--allow-battery`. A dry run works on battery.
- `explain --batch` reads a JSON list of `{fen, moves, recapture_square?, id?}` from stdin.
- `build` writes `insights.json`, `insights.md` and `moves.json` to `insights/` in the data folder (a
  filtered run to `insights/<filter>/`, such as `insights/time-class-blitz/`): the cost of every factor
  with its share of the lost win%, n and a 95% bootstrap interval, over all games, the last 14 days and
  each week; the session, hour and opponent factors; and the opening block (score and opening cost per
  family, repertoire leaks, weakest branches). It reads your history and never changes it, so it needs
  no `--data-dir`. No engine runs unless you add `--engine`, which adds a test of thinking time in
  critical positions: two Stockfish searches per position (its two best lines, and the position after
  a pass), on the board's engine pool, stored in
  `engine-cache.jsonl` in the data folder (keyed by position, depth, lines, engine version, threads
  and hash), so a second run searches nothing.

### Who is "you"? (identity & aliases)

History is keyed to a canonical player, not a username, so games across your Lichess and Chess.com
accounts merge into one profile. Set your handles in ⚙ Settings (or `CHESS_USERNAME` / `CHESS_ALIASES`)
and they all fold into one player, which also drives `player="auto"` side detection. To turn history
off entirely, set `CHESS_HISTORY=0`.

---

## Cloud games (Supabase)

If you keep your analyzed games in a Supabase project, the **Cloud (Supabase)** tab in the Games
panel lists them and opens any of them **straight from the stored analysis**: no re-analysis and no
Stockfish. The review is the same as for a local game: the mistakes and their comments, accuracy,
the win graph, time spent per move, and the coach summary. The best-move and threat arrows work as
for any game; they use your local engine only when you turn them on.

- Filter by speed, your color, result, a date range, and opening, and page through the list with
  **Show more**. Dates are UTC days, and both ends of the range
  are included. The opening filter is a case-insensitive "contains" match in which `%` matches any
  run of characters and `_` matches any single character.
- A game stored without an analysis shows **Not analysed yet** and an **Analyze** button. The local
  engine runs only when you click it.
- Opening a stored analysis also saves it to your local analysis cache and game history when they
  don't have that game yet, so the Insights panel and the mistake puzzles count it.
- The board only reads from Supabase; it never writes to it.

**Point it at your own Supabase project:**

1. Apply the migrations in the `supabase/migrations` folder of the
   [chess-event-log](https://github.com/J-TKim/chess-event-log) repo to your project. They create
   the `chess_games` table and the two read functions the board calls,
   `chess_list_games(p_filter, p_limit, p_offset)` and `chess_get_game(p_game_id)`.
2. Upload your analyzed games. Each row's `session` column holds the game's review session: the
   same JSON this board keeps in its local analysis cache.
3. Give the board your project URL and publishable key, then restart it:

```bash
export SUPABASE_URL=https://<project-ref>.supabase.co
export SUPABASE_PUBLISHABLE_KEY=sb_publishable_...
uv run python scripts/run_web.py --serve
```

Instead of the environment you can put `"supabase_url"` and `"supabase_publishable_key"` in the
`settings.json` in your data directory (shown under **⚙ Settings → About**); `settings.json` wins
where both are set.
Without both values the tab only explains how to turn it on. Requests time out after 20 seconds
(`CHESS_SUPABASE_TIMEOUT`), long enough for a paused free project to wake up.

**Security.**

- The board calls Supabase from its own server process. The key is never sent to the browser, the
  Settings panel or a paired phone, and the Settings API cannot change the URL or the key, so no
  other device can redirect the key elsewhere.
- The Cloud routes sit behind the same guard as every other board route: local-only by default, and
  the pairing key when you allow other devices on your network.
- Use the project's **publishable** (anon) key, never a secret or service-role key. The read
  functions are granted to `anon`, so anyone holding your publishable key can read what they return
  (your public games and their analysis). Keep the key in your local environment or in `settings.json`
  (written owner-only), never in a repository.

---

## Updating

Every install checks for a new release on launch and shows a banner when one is out. The banner is
dismissible per version, and **⚙ Settings → About** has a **Check for updates** button that always
re-checks on demand, plus the version you are on and where your data lives.

How the update is applied depends on how you installed:

| Install | Update |
| --- | --- |
| macOS `.app` | The banner walks you through it: download the new `…-macos.zip`, unzip, drag into Applications replacing the old one. A launched `.app` is read-only, so it cannot replace itself. If you still have `Tintin's AI Chess Analysis.app` (the name before the rename), delete it first: opening it again would bring back its old data folder. |
| Double-click launcher (`.command` / `.bat`) | **Update now** stages it; the launcher applies it the next time you open the app. On Windows, the first update after the rename may close the window without restarting the board; start it again and it finishes the update. |
| `git clone`, run directly or via Claude Code | **Update now** runs `git pull --ff-only` right away, then asks you to restart. A checkout with uncommitted changes is refused untouched, so your work in progress is never stashed or clobbered; run `git pull` yourself once it is clean. |

Your games, analysis cache, puzzle progress and settings live outside the app folder, so updates
never touch them. The first start after the rename to Chess Coach Board moves the old data folder
(`Tintin AI Chess Analysis`, or `tintin-ai-chess-analysis` on Linux) to its new name, unless you set
`CHESS_DATA_DIR`; if both folders exist, the new one is used and the old one is left as it is. Set
`CHESS_UPDATE_CHECK=0` to turn the check off entirely.

---

## Configuration

Most people never need to configure anything. The common options live in the in-app **⚙ Settings**
panel (no file editing): your **username** and other accounts, an optional **Lichess token**, your
**skill level**, and, under *Advanced*, the **Stockfish path**, a **local AI model**, and the puzzle
toggles. Saving applies immediately, to both the standalone app and the Claude Code workflow (they
share one `settings.json`).

To use the board from a **phone or tablet**, turn on *Settings → Engine & AI → Allow other devices on
my network to connect* and restart the app, then press **📱 Phone** and scan the QR code with the
device (on the same Wi-Fi). The code carries a private pairing key, kept owner-only in `pairing.json`
in your data folder, so other devices on the network can't use the board without it. A paired device
stays paired when the app restarts; **New pairing key** in the 📱 Phone panel replaces the key, and
every device then has to scan the new code. The connection is plain HTTP, so still only do this on a
network you trust.

Everything is also settable via environment variables (`settings.json` wins where both are set). The
handful worth knowing:

| Variable | Purpose |
| --- | --- |
| `STOCKFISH_PATH` | Force a specific Stockfish binary (otherwise auto-detected). |
| `CHESS_USERNAME` / `CHESS_ALIASES` | Your handle(s), for side-detection and merging history across accounts. |
| `CHESS_LOCAL_LLM_BASE_URL` / `CHESS_LOCAL_LLM_MODEL` | Run the AI on [your own model](#run-the-ai-on-your-own-model-instead-of-claude) instead of Claude. |
| `CHESS_LOCAL_LLM_API_KEY` / `CHESS_LOCAL_LLM_API_KEY_HEADER` | API key for a hosted provider, and (rarely needed) which header to send it in. |
| `CHESS_ANTHROPIC_API_KEY` / `CHESS_ANTHROPIC_MODEL` | Run the AI on the Anthropic API with your own key (billed per token) instead of a Claude subscription. |
| `SUPABASE_URL` / `SUPABASE_PUBLISHABLE_KEY` | Open your analyzed games stored in Supabase ([Cloud games](#cloud-games-supabase)). |
| `CHESS_UPDATE_CHECK=0` | Don't check for new releases. |
| `CHESS_HISTORY=0` / `CHESS_PUZZLES=0` | Turn off game history, or the puzzle trainer. |

The full list (analysis depths, ports, cache sizes, profile windows, data directory, puzzle knobs, …)
lives in `server/config.py`.

---

## Running the tests

```bash
uv sync --extra dev          # pulls in pytest (one time)
uv run python -m pytest
```

The suite is all fast unit/mock tests with no Stockfish, no network, and no `claude` CLI (the
engine, the Lichess API, and the chat are mocked), so it runs in well under a second and never
spends Agent-SDK credit. It also runs on every push / PR via GitHub Actions (`.github/workflows/ci.yml`).

---

## Project layout

```
server/
  config.py          # all tunables (env-driven)
  core/              # engine pool, evaluation math, game analysis, session, engine_line,
                     #   history (game records + motifs + coaching profile), lifecycle watchdog,
                     #   puzzles (Glicko-2 rating, shard fetch, mistake puzzles, storm)
  insights/          # engine-confirmed tagger, cost tables (bootstrap CI), opening leaks, session
                     #   factors, the time test, move explainer, the shared ranking formatter, and
                     #   the `python -m server.insights` CLI
  mcp_server.py      # MCP tools; boots the web server in a background thread
  claude_bridge.py   # headless `claude -p` for the chat + puzzle coach (subscription)
  web/               # FastAPI app + board/chat/insights/puzzle routes + uvicorn runner
frontend/            # no-build single page (index.html + main.js and its ES modules notes.js and
                     #   insights.js + styles.css, vendored chessground)
scripts/             # run_web.py (standalone board), validation/smoke scripts
example_pgns/        # sample games (game1.pgn White, game2.pgn Black)
tests/               # pytest suite
```

---

## Limitations / notes

- The web board is **no-build and vendored** (chessground & chess.js ship with it), so once set up
  it renders fully offline; only first-time setup needs the network.
- In-browser chat requires the `claude` CLI installed and logged in, and draws from your Agent SDK
  credit; the terminal path is the zero-extra-cost fallback. (Or point it at
  [your own model](#run-the-ai-on-your-own-model-instead-of-claude) to skip Claude entirely.)
- Engine analysis is fixed-depth and cached for reproducibility, so evals can differ slightly from
  Lichess near classification boundaries. That's expected.

---

## FAQ

### How do I install the `claude` CLI, and how is it different from the Claude app?

The `claude` CLI (Claude Code) is a separate program that runs in your computer's **terminal**. It
is not the Claude desktop app or the claude.ai website, but it signs in with the **same Claude
subscription**, so there's no extra account, no API key, and no per-token bill. This tool uses the
CLI behind the scenes to write the plain-English coaching, which is why you need it installed and
logged in.

<details>
<summary><strong>Show installation steps</strong></summary>

<br>

Open a terminal and install Claude Code with one of these (the native install is recommended):

```bash
# macOS / Linux / WSL
curl -fsSL https://claude.ai/install.sh | bash

# Windows (PowerShell)
irm https://claude.ai/install.ps1 | iex
```

Or use a package manager: `brew install --cask claude-code` (macOS) or
`winget install Anthropic.ClaudeCode` (Windows).

Then run `claude` once and follow the prompt to log in with your Claude subscription. After that,
restart the app (or reload Claude Code) and the AI coach will work. Full details are in the
[Claude Code docs](https://docs.claude.com/en/docs/claude-code/overview).

</details>

> The engine review itself (the mistake list, eval bar, win graph, and arrows) works without the
> CLI. You only need it for the conversational coaching and the AI summaries.

---

## License & credits

Created and developed by **[Dmitri Demler](https://github.com/DimaPdemler)**.

Chess Coach Board continues
[Tintin's AI Chess Analysis](https://github.com/Chess-analysis-mcp/tintins-chess-analysis) under a
new name and is maintained by J-TKim.

Project website: **[j-tkim.github.io/chess-coach-board](https://j-tkim.github.io/chess-coach-board/)**.

This project is licensed under the **MIT License**. See [`LICENSE`](LICENSE). Third-party components
keep their own licenses:

| Component | License | How it is used |
| --- | --- | --- |
| [chessground](https://github.com/lichess-org/chessground) | GPL-3.0 | Vendored under `frontend/vendor/` |
| [python-chess](https://python-chess.readthedocs.io/) | GPL-3.0 | Python dependency |
| [Stockfish](https://stockfishchess.org/) | GPLv3 | Separate binary, run as its own process |
| [chess.js](https://github.com/jhlywa/chess.js) | BSD-2-Clause | Vendored under `frontend/vendor/` |

With thanks to contributors:

- **[riskydissonance](https://github.com/riskydissonance)** and **[Leland Olney](https://github.com/JohnnyPrimus)**: Chess.com API integration.

It also stands on the shoulders of others:

- **[Stockfish](https://stockfishchess.org/)**: the chess engine doing the actual analysis.
  Stockfish is licensed under the **GNU GPL v3**; this project invokes it as a separate binary and
  does not include or modify its source. The app/launcher downloads the official Stockfish build
  when no system install is found.
- **[python-chess](https://python-chess.readthedocs.io/)** (GPL v3): PGN parsing, move
  generation, and board logic.
- **[chessground](https://github.com/lichess-org/chessground)** & **[chess.js](https://github.com/jhlywa/chess.js)**: the interactive board UI (vendored under `frontend/vendor/`, no CDN).
- **[Lichess puzzle database](https://database.lichess.org/#puzzles)** (CC0): the tactics puzzles behind the trainer.
- **Opening names** come from the **[Lichess `chess-openings`](https://github.com/lichess-org/chess-openings)** ECO dataset (CC0), vendored in `server/data/eco/`.
- **[FastAPI](https://fastapi.tiangolo.com/)**, **[uvicorn](https://www.uvicorn.org/)**,
  **[Pydantic](https://docs.pydantic.dev/)**, and the **[MCP](https://modelcontextprotocol.io/)**
  Python SDK power the server.

Trademarks (Lichess, Chess.com, Claude, Anthropic) belong to their respective owners; this is an
independent project not affiliated with any of them.
