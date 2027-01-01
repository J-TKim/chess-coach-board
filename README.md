# Chess Coach Board

[![CI](https://github.com/J-TKim/chess-coach-board/actions/workflows/ci.yml/badge.svg)](https://github.com/J-TKim/chess-coach-board/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Based on [Tintin's AI Chess Analysis](https://github.com/Chess-analysis-mcp/tintins-chess-analysis) by Dmitri Demler (MIT).

Chess Coach Board reviews your chess games on your own computer. The chess engine Stockfish finds your mistakes, the board shows
what you should have played, and the positions you got wrong come back as exercises. With a Claude subscription, an Anthropic
API key or an AI model of your own, the app also explains moves in words and answers your questions. You use it in the browser,
on your computer or on your phone.

<p align="center">
  <img src="docs/screenshots/review.jpg" width="900" alt="A reviewed game with a coach note open: the chessboard with a red arrow for the move played and a green one for the better move, the win chance above the board, the buttons for the steps of the note, the graph of the win chance over the whole game, the coach's sentence, and a box for your own note">
</p>

**What you need:** a computer with macOS, Windows or Linux, a browser, and internet for the first start. You do not need a chess
account, Python or Stockfish: the first start installs what is missing. The AI is optional.

**How to start:**

1. [Download the ZIP](https://github.com/J-TKim/chess-coach-board/archive/refs/heads/main.zip) and unzip it.
2. Open the folder and double-click **`Chess Coach Board.command`** (macOS, Linux) or **`Chess Coach Board.bat`** (Windows).
3. A page opens in your browser and shows the progress. When the app is ready, type your Lichess or Chess.com username.

If your computer refuses to open the file, see [Installation](#installation). If you use Claude Code, see
[I want it inside Claude Code](#-i-want-it-inside-claude-code).

**On this page:** [Installation](#installation) · [Where to find what](#where-to-find-what) · [Review a game](#review-a-game) ·
[Train every day](#train-every-day) · [Insights and openings](#insights-and-openings) · [The AI coach](#the-ai-coach) ·
[Phone or tablet](#phone-or-tablet) · [Updating](#updating) · [Settings and data](#settings-and-data) ·
[Cloud games](#cloud-games-supabase) · [For developers](#for-developers) · [Questions](#questions) ·
[License & credits](#license--credits)

## Installation

### 🎯 I just want to review my games

<a id="review-mac"></a>
**macOS:** unzip [the ZIP](https://github.com/J-TKim/chess-coach-board/archive/refs/heads/main.zip) and double-click
`Chess Coach Board.command`. A Terminal window opens. Leave it open while you use the app. The file is not signed, so macOS may
block it the first time. In that case open **System Settings → Privacy & Security**, scroll down to the message about the file
and click **Open Anyway**. On older versions of macOS you can also right-click the file and choose **Open**
([Apple's help page](https://support.apple.com/102445)).

<a id="review-windows-linux"></a>
**Windows:** unzip the whole ZIP first (right-click the ZIP → **Extract All**), because the start file needs the files next to
it. Then double-click `Chess Coach Board.bat`. If SmartScreen warns, click **More info**, then **Run anyway**.

**Linux:** unzip the ZIP, double-click `Chess Coach Board.command` and let it run. If your file manager shows the text of the
file instead, open a terminal in the folder and type `./"Chess Coach Board.command"`. The installer may ask for your password
in the terminal window, because it installs Stockfish with `apt`, `dnf` or `pacman` if you have one of them.

**The first start** shows its progress in the browser. It installs [uv](https://docs.astral.sh/uv/) (a tool that manages
Python), Python with the needed packages, and Stockfish if you don't have it. On a fast connection this took about half a minute
in a test. Then the app asks for your username. Without a chess account, press `Esc` and go to
**Games → Add games → Paste PGN**. PGN is the text format in which chess sites export games.

**Every later start:** double-click the same file. The app reviews the new ones among your latest Chess.com games, or opens
your latest game. **To stop,** close the browser tab. The app ends a few seconds later.

### 🤖 I want it inside Claude Code

Claude Code is Anthropic's coding assistant for the terminal (the window for typed commands). It talks to this app through MCP,
a standard way to give an AI assistant extra tools.

```bash
git clone https://github.com/J-TKim/chess-coach-board.git
cd chess-coach-board
./install.sh                                              # macOS, Linux
powershell -ExecutionPolicy Bypass -File .\install.ps1    # Windows
```

The installer does the same as the first start above and asks for your Lichess username. Press Enter to skip it. A Chess.com
name goes into **Settings → Accounts**. At the end the installer checks the installation. Repeat the check with
`uv run python -m server.doctor`.

Then open Claude Code in this folder. The file `.mcp.json` already registers the server `chess`. Paste a game as PGN and write
*"analyze this game, I was White"*. Claude reviews it, opens the board at `http://127.0.0.1:8765` and can answer *"why was move
12 bad?"* with lines from Stockfish. To see the game, press **Return to review** on **Today**. If the page was open already,
reload it first. Close the double-clicked app before you start Claude Code, so that the two do not compete for the same address.

| Tool | What it does |
| --- | --- |
| `analyze_game` | Reviews a game from its PGN and opens the board |
| `fetch_games`, `fetch_game` | Load a player's recent games from Lichess or Chess.com, or one game by its link (from Chess.com only your own games of the last 12 months) |
| `get_engine_line` | The best line in a position, or why a move is good or bad |
| `goto_mistake` | Moves the review to one of the mistakes |
| `get_player_profile` | Your recurring mistakes over all reviewed games |
| `get_move_notes` | Your notes on moves and the coach's feedback on them |
| `save_coach_note` | Saves an explanation of one of your moves, which the review page plays on the board step by step |
| `next_puzzle`, `solve_puzzle` | Solve puzzles in the terminal, in the same session as the page |

<details>
<summary>Build the macOS app yourself, or install without uv</summary>

**macOS app.** `./scripts/build_app.sh` puts `Chess Coach Board.app` into this folder. Drag it into **Applications** and open
it. It is not signed, so the first start needs **Open Anyway** as above. It also needs internet for its first start. Its log is
`~/Library/Application Support/Chess Coach Board/launch.log`. To change the icon, replace `assets/app_icon.png` and build again.

**Without uv.** Any Python 3.11 or newer works. Install [Stockfish](https://stockfishchess.org/download/) yourself, create a
virtual environment, run `pip install -r requirements.txt` in it and start the app with `python scripts/run_web.py --serve`.
Started this way, the app does not ask for your username or open your latest game, and it runs until you press `Ctrl-C`. An
Anthropic API key also needs the package `anthropic`. For Claude Code, set `"command"` in `.mcp.json` to the full path of that
Python and `"args"` to `["-m", "server.mcp_server"]`.
</details>

## Where to find what

| Menu | What is there |
| --- | --- |
| **Today** | Your next exercise, the other exercises, **Storm**, **Books** if you have added problems of your own, and your last game. At the top are your training streak and how many exercises you have finished today. Press them to open **Progress**, your last 7 training days |
| **Games** | Open a game to review it, or press **Add games** for new ones. The button **Insights** shows your results and where you lose the most win chance |
| **Openings** | Your results by opening position, and opening mistakes you repeat |
| **Settings** | Accounts, coaching, exercises, **Phone** (the app on a phone or tablet), engine and AI, version and data folder |

A game you open gets its own page, with the opponent's name at the top. An exercise gets its own page too. The back arrow at the
top brings you out again. **Return to review** on **Today** leads to the game you looked at last. On a phone or in a narrow
window the menu is at the bottom, and it is hidden inside a game or an exercise.

## Review a game

**Games** lists the games you reviewed before. They open without a new analysis. For new ones press **Add games** and choose a
source:

| Source | What it does |
| --- | --- |
| **Lichess** | Recent games of any player. **Set as my account** makes the name yours |
| **Chess.com** | Recent games of any player. **Sync new games** reviews the new ones among your 5 latest games (you can change the number). It needs your Chess.com name in **Settings → Accounts**. Chess.com can publish a finished game with a delay |
| **Paste PGN** | Paste a game or use **Upload .pgn**, then press **Analyze**. A file with many games is reviewed game by game, until you open another game. You can also drop a file anywhere on the **Games** page |
| **Cloud (Supabase)** | Games from your own database, see [Cloud games](#cloud-games-supabase) |

You can step through the moves at once while the engine works. When the review is ready, the board goes to your first mistake,
unless you have moved through the game already. The header shows your win chance in the position on the board.

- **Two moves.** When a move was not the best one, you see the move played and the better move, each with your win chance after
  it. This goes for both players: on your opponent's move, the better one leaves you the lower chance. A sentence explains the
  better move, and at a mistake also what the move allowed. At one of your mistakes, the board shows the position before the
  move with both moves as arrows. The outlined arrow shows the move played. The solid green arrow shows the better move.
  The outline is green for a good move and red otherwise. Click one of the two moves to see only its arrow, and click it again
  to see both. At any other move, click one of the two to get the same picture. When you step through the game, the two moves
  are there right after each of your mistakes too, with the green arrow.
- **Next mistake** takes you to the next one. If you have stepped to another move, **Return** brings you back to the mistake.
- **Try a move.** Move a piece on the board. The text says how good your idea is, and a red arrow shows the opponent's best
  reply. **Back to the game** takes you back.
- **Your win chance** shows the whole game as a curve, from your side. A circle marks an inaccuracy, a diamond a mistake and a
  square a blunder. A click on a mark opens that mistake, a click elsewhere jumps to that move.
- **Coach notes.** Ask Claude in the terminal to explain a move and to save it as a coach note. The note opens by itself with
  the game or its mistake, and the board plays it: **Next** goes from step to step, each with a sentence and a few arrows. The
  cross closes the note. To open it again, press **Show** under the opponent's name, or **Coach's lesson** on a computer.
  When the move comes back in **From your games**, **Coach's lesson** stands below your answer and leads to the note.
- **My note** asks *"Why did you play this?"* on any of your own moves. **Check my reasoning** lets the AI compare your reason
  with the engine's lines. A move you planned to play next is tried after the opponent's best reply.
- **Line facts** gives the reason in short, both lines and the material after them. Click a move to see its position.
- **Mistakes** lists your inaccuracies, mistakes and blunders, each with your win chance before and after it. **Move list**
  shows all moves, with the same marks for you and your opponent. Your opponent's mistakes do not count among yours.
- **Time used** shows the time per move, if the game has clock data. A mistake played in 10 seconds or less with more than half
  of the clock left is marked as rushed.
- **Full summary** and **Chat** hold the AI's summary of the game and your questions, see [The AI coach](#the-ai-coach).
- **Review tools.** **Show best moves** draws up to three good moves in green, the best one thickest. Right after one of your
  mistakes it draws the move you should have played. **Show threats** draws in red what the side that just moved wants to play
  next. **Flip board** turns the board. **Review …'s side** (with your opponent's name) reviews the same game from the
  opponent's side.

On a phone, all of this is below the board. On a computer it is beside the board, and the last four points are behind the
buttons **Mistakes**, **All moves**, **Coach** and **Tools**.

**Keys:** `←` `→` previous and next move, `Space` next move, `↑` `↓` start and end of the game, `n` `p` next and previous
mistake, `f` flip the board, `l` best moves, `t` threats.

**What counts as a mistake.** The app turns the engine's evaluation into a win chance between 0 and 100% with the formula of
Lichess. A move that loses 5 points is an inaccuracy (`?!`), 10 points a mistake (`?`), 15 points a blunder (`??`). These limits
are wider for lower ratings and fast games, and narrower for higher ratings and slow games. To set the level yourself, press
**Set manually** under **How strict?** in **Settings → Coaching**. Games you reviewed before keep their marks. A move you try on
the board is judged with the limits of the game, and the better move of the review always counts as good.
Your opponent's moves are judged with the same limits. The engine searches to a set depth, so
close cases can differ from Lichess. The move that the engine itself chose there gets no mark.
With at most seven pieces on the board, the app also asks the Lichess endgame tablebase: a move that keeps the exact result
(win, draw or loss) gets no mark.

**Mistake tags.** Each mistake gets one tag from the engine's lines, for example: allowed a mate, allowed a fork, left a piece
hanging (it can be taken for free), missed a tactic, weakened the king, or a slip in the opening or endgame. The tags feed the
insights and the exercises.

## Train every day

<p align="center">
  <img src="docs/screenshots/today.jpg" width="250" alt="The Today page on a phone: the training streak and the number of finished exercises at the top, the next exercise with a small chessboard and the button Continue, and the other exercises below it">
  <img src="docs/screenshots/drill.jpg" width="250" alt="A Tactic or not? card on a phone before the answer: the position, the question and the buttons Tactic and No tactic">
  <img src="docs/screenshots/drill-result.jpg" width="250" alt="The same card after the answer: No tactic was right, and the text and the board show why the tempting move fails">
</p>

**Today** picks your next exercise. Press **Start**, or **Continue** if you have begun it. You can also press any other exercise
there. After the last card of the day, the button for the next card leads to the next exercise.

A tactic is a short forced sequence of moves that wins material or gives mate. Its first move can be a check, a capture or a
quiet move that makes a threat. A half-move is one move by one side.

| Exercise | Your task | Where the cards come from | What counts as right |
| --- | --- | --- | --- |
| **Tactic or not?** | Say whether the position has a tactic. After **Tactic**, play it | Your reviewed rapid games | **No tactic** on a card without one, or **Tactic** and every move at the first try |
| **Safety** | Is the marked move **Safe** or **Unsafe**? After **Unsafe**, tap the piece you lose, or your king if it is mate | Your reviewed rapid games: moves that lost a piece or allowed mate within three moves, and safe moves from the same games | The right answer and the right piece |
| **Tactics** | Find the best moves | [Lichess puzzle database](https://database.lichess.org/#puzzles) | Every move, without a wrong try or a hint |
| **From your games** | Find a better move than you played | Mistakes and blunders from all your reviewed games | The better move from the review, or any other that loses less win chance than an inaccuracy |
| **Endgames** | Win, or hold the draw, for five moves against the engine | Endings from your reviewed rapid games | None of your moves gives the win or the draw away, at the first try |
| **Line vision** | Read the next 3 to 7 half-moves of a game without seeing them on the board, then show the first move of the tactic that follows | Lichess puzzle database and the games its puzzles come from | The right start and target square |
| **Storm** | Solve as many puzzles as you can in three minutes | Lichess puzzle database | See below |
| **Books** | Solve problems from your own books or courses, chapter by chapter | A file you add yourself, see below | Every move, without a wrong try or a hint |

**From your games** and **Endgames** need Stockfish. **Tactic or not?** needs it only for a move that is not in the stored
solution. Stockfish checks the possible moves while you think, so the answer to your move is usually there at once. The
exercises from your own games need reviewed games first.
**Tactic or not?** also accepts another move that wins material or gives mate within six half-moves. A move that wins later or
gives up material counts as well if Stockfish rates it at most half a pawn below the stored one. A move that is only safe does
not. The rating does not count on a card with a mate, and instead of a mate in one only another mate in one is right.
**Tactic or not?** shows only cards *with* a tactic until you prepare cards without one, with `prepare --mode scan` from the
[Command-line tools](#command-line-tools).

**Rules for all exercises except Storm:**

- **Daily goal.** The goal is 10 cards per exercise, or fewer if there are not enough cards. In **From your games** it is the
  cards that are due plus up to 10 new ones, at most 30. In **Endgames** it is the number of cards that are ready that day, at
  most 10; an ending from a game that was reviewed today counts from the next day. A check mark on **Today** marks a finished
  exercise. If there are cards left after the goal, **More cards** lets you go on. **Books** has no goal. A training day starts
  at 3 AM.
- **The first try counts.** You may go on after a wrong move, but the card counts as missed.
- **Missed cards come back** from the next day on, a few per day. In **From your games** and **Endgames** a card is finished
  after two right first tries in a row, at least three days apart. In **Tactics** a missed puzzle comes back after three days at
  the earliest, at most 4 of the first 10 puzzles of a day, until you solve it at the first try. Puzzles above your rating wait
  until your rating is there. All others come only once as long as there are new ones. In **Books** a missed problem comes back
  at the end of its chapter. In **Safety** at most two missed unsafe cards come back a day.
- **Why a move fails.** After a wrong move in **Tactics** and **Books** the board plays the opponent's best answer, with a red
  arrow and a short sentence. Then both moves go back, and a clue says what to look for. A tap ends it sooner. It needs
  Stockfish.
- **One more question.** Some cards go on after your answer: play the opponent's punishing move, or say what you would play when
  there is no tactic. This does not change the result.
- **Confirm.** On a touch screen, an answer or a move counts only after you press **Confirm**, so a slip of the finger does no
  harm. Only **Unsafe** does not need it, because you tap the piece next. **Hint**, **Show solution** and **Skip** ask once more
  too. With a mouse, one click is enough.
- **After your answer** you read why it was right or wrong, and the board plays the line. The buttons above the board switch
  between the positions. **Next card** goes on.
- **Keys:** `1` and `2` press the left and the right answer button, `Enter` goes to the next card, `←` and `→` step through the
  line after your answer.
- **Explain why** asks the AI for the idea behind the solution. You find it in **Tactics**, **From your games** and **Books**,
  on **Tactic or not?** cards with a tactic, and in the review after a **Storm**.

**Your puzzle rating** changes only with **Tactics**, and not with a missed puzzle that came back. It uses Glicko-2, a rating
system that also tracks how certain the rating is, and starts at 1500. The puzzles are about 200 points easier than your
rating. The menu **Difficulty** makes the next ones easier or harder. **Train my weaknesses** in the same menu prefers the
motifs you miss. By default, about 6 of 10 puzzles start with a quiet move (no check, no capture), 3 with a capture and 1 with
a check. 4 of 10 are from the opening, 4 from the middlegame and 2 from the endgame. Without this mix most of them would start
with a check. About one in five puzzles is a tactic that you missed in one of your own rapid games, as long as such a card is
due or new and you have not changed **Difficulty**. A small set of puzzles is included. The full set loads in the background
after your first puzzle.

**Line vision** starts with 4 half-moves. After ten cards with 8 or more right, the lines get longer or the tactics harder, in
turn. With 5 or fewer right it goes the other way.

**Storm** adds 5 seconds for every five solved in a row and takes 8 seconds for a wrong move. A move counts at once, on a touch
screen too. **Exit** asks before it ends the run. After the run you can go through its puzzles, the missed ones first. Storm is
unrated and keeps your best score. The training streak counts the days on which you finished a card or started a Storm.

**Books** stands under **Storm** as soon as you have added problems of your own. It takes the problems of a chapter in order.
After the last one it brings back those you missed, until you have solved each of them at the first try. Press the name of the
chapter at the top to see all chapters and to change to another one. Books has no rating, and **Progress** does not show it.
With a program of your own that reads photos, **Add from a photo** in the list of chapters lets you add a problem you missed
in a printed book.

<details>
<summary>Your own problems for Books</summary>

Put a file `books.jsonl` into the folder `puzzles` in your [data folder](#settings-and-data). Every line is one problem, and
the order of the lines is the order on the screen:

```json
{"id": "forks-1", "book": "My first book", "chapter": "Forks", "fen": "r3k3/8/8/3N4/8/8/8/6K1 w - - 0 1", "moves": ["d5c7", "e8d7", "c7a8"]}
```

| Key | What it holds |
| --- | --- |
| `id` | A name that no other line has. Your answers are stored under it, so keep it |
| `book`, `chapter` | The two titles in the list of chapters |
| `fen` | The position as text. The side to move solves the problem |
| `moves` | The solution: your move, their reply, your next move and so on. The last move is yours. A reply may stand at the end only if it ends the game, for example with stalemate |
| `also` | Optional. One list for each of your moves, with other moves that are just as good: `[["d5b6"], []]`. Such a move solves the problem. A last move that mates needs no list, every mate counts |
| `wins` | Optional, in the same form: moves that still win, but by less. They are taken back and do not count as a miss |
| `goal` | Optional: `win` or `draw`. With `win` the board can also say that a wrong move gave the win away |

Moves are written as start and target square, with a `q` at the end for a new queen (`a7a8q`). The board makes only queens. A
line that cannot be used is left out. The terminal window of the app, or `launch.log` of the macOS app, names the line and the
reason.
</details>

<details>
<summary>Problems from a photo</summary>

The board does not read photos itself. It stores the photo and shows what your program writes. The button appears only while
the folder `book-photos` exists inside `puzzles`, beside `books.jsonl`.

Each photo gets a random `<id>` of 16 lower-case hexadecimal digits. The four files in `book-photos` share that name.

| File | Who writes it | What it holds |
| --- | --- | --- |
| `<id>.photo` | The board | The photo as you sent it |
| `<id>.read.json` | Your program | The boards it read, each with a number and a position (`fen`), or why it failed |
| `<id>.add.json` | The board | The numbers you picked and their positions, including any changes you made |
| `<id>.done.json` | Your program | The numbers it added (`added`) and a reason for each one it left out (`unclear`) |

Your program writes the first or second line to `<id>.read.json` and the third to `<id>.done.json`.

```json
{"state": "read", "boards": [{"number": "4-1", "fen": "r3k3/8/8/3N4/8/8/8/6K1 w - - 0 1", "unsure": ["d5"], "known": false}]}
{"state": "failed", "reason": "The edge of the board is cut off."}
{"added": ["4-1"], "unclear": [{"number": "4-2", "reason": "More than one move solves it."}]}
```

For each board, `unsure` lists the squares to check and `known` says whether the problem is already on your list. You can
change any square and the side to move before you add it.

Write each file once, first under a name ending in `.tmp` in the same folder, then rename it in one step. Your program puts
the problems into `books.jsonl` under **Missed book problems** and deletes old files from `book-photos`.
</details>

**Progress** shows how many exercises you finished on each of your last 7 training days, how often you were right on the first
try, and your puzzle rating. Press a day to see its cards. On a phone or in a narrow window, press an exercise in the list of
today to open it. **All numbers** has the rest, for example your best streaks and the motifs to work on.

## Insights and openings

<p align="center">
  <img src="docs/screenshots/insights.jpg" width="800" alt="The Insights page: the games won and lost and the average accuracy of the last 30 days, and the causes of your mistakes as bars, ranked by the share of the win chance you lost">
</p>

Press **Insights** on the **Games** page. On a computer, **Today** has a short version that opens the same page. The button at
the top of the page shows the period, at first **Last 30 days**. Press it to choose another period or a time class.

- At the top are the games you won and lost and your average accuracy.
- **Share of the win chance you lost** ranks the causes of your mistakes, for example **Missed tactics** or **Hanging pieces**.
  Press a cause to see positions from your games, and press a position to open its game at that move. The buttons
  **Practise Tactics**, **Practise Safety** and so on start the exercise for a cause. **Few games so far** marks a cause with
  fewer than 5 games or 30 moves. Its share is only a hint.
- **By phase** and **Time on the move** split the same loss by the phase of the game and by the time you took for the move.
- **Has it got better?** shows how much win chance you lost per game in each of the last four weeks, whatever period you choose.
- **Last session** has your last day with rated games and up to 12 weeks: your rating by week, errors per 100 moves, hung
  pieces and allowed mates, and how often you were right in **Tactic or not?**, **Safety**, **Endgames** and **Line vision**.
  Only rated games count. For Chess.com these are the games that came in by **Sync new games** or the automatic sync.
- **More ways to look at it** ranks openings, colours, the opponent's rating and more. An entry needs at least 5 games and 30
  moves. The range behind a number is a 95% confidence interval: the true value is probably inside it, and a wide range means
  that you have too few games to be sure.

<p align="center">
  <img src="docs/screenshots/openings.jpg" width="800" alt="The Openings page: a position after three moves with a red arrow for your weak move and a grey one for the other, and beside the board both moves with your score, the first marked Weak">
</p>

**Openings** shows your results for each colour, not theory. You see one position at a time, with the moves that came next in
your games and your score after each. Press a move to go there. A red arrow or **Weak** marks lines that cost you most, and
**Weakest** leads to the first of them. **Repeated leaks** are positions you got wrong in more than one game.
**Practise N positions** turns a line's mistakes into exercises. **Practise from here** opens a position with the answer hidden.

## The AI coach

The AI writes the game summary, answers in the chat, checks your notes (**Check my reasoning**), explains puzzles
(**Explain why**) and sums up a Storm run (**Summarize my run**). It gets the engine's lines as facts, so it does not have to
calculate itself. Everything else works without AI.

| Way | What you need | Where to set it up |
| --- | --- | --- |
| Claude subscription (default) | The `claude` command, installed and logged in, see [Questions](#questions) | Nothing to set |
| Anthropic API key | A key from `console.anthropic.com`. Anthropic bills you per use | **Settings → Engine and AI**, under **Claude** |
| Your own model | A program with an OpenAI-compatible interface: on your computer ([Ollama](https://ollama.com), LM Studio, llama.cpp, [LiteLLM](https://github.com/BerriAI/litellm)) or a hosted service | **Settings → Engine and AI**, under **My own AI model** |

If you set more than one, your own model wins, then the API key, then the `claude` command. **Settings** says which one is
active, and offers the Claude models you can pick with an API key.

- For a model on your computer, start its server and press **Detect models**. This looks at Ollama's usual address. For another
  program, type its **Address** first. From the models that it finds, pick one, then save the address and the model. For a hosted
  service, enter **Address**, **Model** and **API key**.
- **Use my history** (**Settings → Coaching**) lets the chat use your recurring mistakes. The game summary always uses them.
  **Write the full summary for every game** does that for every game you open, without a click. It is off at first.

<details>
<summary>Your own checklist for "Check my reasoning"</summary>

Put a file `principles.json` into your data folder. The feedback then shows the `id` of each rule you covered or skipped:

```json
{"principles": [{"id": "safe-move", "name": "Safe move",
  "rule": "Before you move, check that none of your pieces can be taken for free",
  "sources": [{"title": "A video or a book chapter", "url": null}],
  "studied_on": "2026-01-05", "detector": "safe_move", "status": "auto"}]}
```

`status` is `auto` with a `detector` from `server/insights/principles.py`, or `manual` with `"detector": null`. Rules with the
detector `safe_move`, `clock_checkpoints`, `forcing_with_mate` or `free_piece_no_recapture` also appear in **Insights** under
**Habits kept**. If the file has mistakes, the note box says so.
</details>

## Phone or tablet

Open **Settings → Phone** on your computer and turn on **Allow other devices on my network to connect**. Restart the app, open
**Settings → Phone** again and scan the QR code with the phone. Both devices must be on the same Wi-Fi, and the computer must
stay awake with the app open. The code holds a private key that pairs the phone's browser with your computer. The connection
is not encrypted, so use only a network you trust. **Problems connecting?** lists the usual causes of connection trouble.

To save further scans, turn on **Remember phones on this network** there. Scan the code once, or open the board again in a
browser that is already paired. From then on the phone opens the board with the address alone, in any browser, but only on
this network. Someone on the network who imitates the phone's address gets in too. Some Wi-Fi repeaters show one address for
all devices behind them, so remembering one phone can let all of those devices in.

Turn the switch off or use **New key** to forget the phones. A browser that is already paired stays paired until you use
**New key**.

On macOS 27 the switch needs a Python that macOS lets see the devices of the network. Python from Homebrew works, the one that
uv downloads does not.

## Updating

There are no releases of this project yet, so **Settings → About → Check for updates** says "No newer release found." even when
the code has changed. To get the newest version:

- **ZIP:** close the app, [download the ZIP](https://github.com/J-TKim/chess-coach-board/archive/refs/heads/main.zip) again and
  use the new folder. Its first start installs the packages again.
- **Git:** run `git pull` in the folder and start the app again. If you built the macOS app yourself, build it again.

Your games, settings and progress are outside this folder, so you keep them and can delete the old one.

## Settings and data

**Settings** has six groups: **Accounts**, **Coaching**, **Exercises**, **Phone**, **Engine and AI** and **About**. A switch or
a choice is saved at once, a text with the **Save** button beside it. The app and Claude Code share these settings. Your data is
in one folder, shown under **About**: `~/Library/Application Support/Chess Coach Board/data` on macOS,
`%APPDATA%\Chess Coach Board\data` on Windows, `~/.local/share/chess-coach-board/data` on Linux. A data folder from before this
project was renamed is moved there at the first start.

**What goes over the internet:** requests for games to Lichess, Chess.com and your Supabase project, the download of puzzles,
positions with few pieces to the Lichess endgame tablebase (a database of solved endings), the update check, a short check with
lichess.org whether you are online, and what the AI needs: your question or note, the position, or the facts of the reviewed
game with both players' names. For **Line vision** the app sends Lichess the ids of the games its puzzles come from and gets
their moves. Your game history stays on your computer, apart from the summary of it that the AI receives.

Most people need no environment variables. Values from **Settings** win over them. Almost all are in `server/config.py`.

| Variable | Purpose |
| --- | --- |
| `STOCKFISH_PATH` | Use a certain Stockfish program |
| `CHESS_USERNAME`, `CHESS_CHESSCOM_USERNAME`, `CHESS_ALIASES` | Your Lichess name, Chess.com name and other names. Games under all of them count as yours |
| `LICHESS_TOKEN` | A personal Lichess token, for a higher limit on requests |
| `CHESS_DATA_DIR` | Another data folder |
| `CHESS_WEB_HOST`, `CHESS_WEB_PORT` | Address and port of the page (`127.0.0.1`, `8765`) |
| `CHESS_ENGINE_THREADS`, `CHESS_ENGINE_POOL_SIZE` | Threads per engine and number of engines (`2` and `2`) |
| `CHESS_ANTHROPIC_API_KEY`, `CHESS_ANTHROPIC_MODEL` | The AI with an Anthropic API key |
| `CHESS_LOCAL_LLM_BASE_URL`, `CHESS_LOCAL_LLM_MODEL`, `CHESS_LOCAL_LLM_API_KEY`, `CHESS_LOCAL_LLM_API_KEY_HEADER` | The AI with your own model: address, model, key, and the name of the header for the key if the service needs a special one |
| `CHESS_DAY_START_HOUR` | Hour at which a training day starts (`3`) |
| `CHESS_HISTORY=0`, `CHESS_PUZZLES=0`, `CHESS_TABLEBASE=0`, `CHESS_UPDATE_CHECK=0` | Turn off the game history, the training, the tablebase or the update check |

## Cloud games (Supabase)

Optional, for people who keep reviewed games in their own [Supabase](https://supabase.com) database.
**Games → Add games → Cloud (Supabase)** lists them and opens them without a new analysis. The app only reads from the database.

<details>
<summary>Setup and details</summary>

1. Apply the [migrations of chess-event-log](https://github.com/J-TKim/chess-event-log/tree/main/supabase/migrations) to your
   project. They create the functions `chess_list_games` and `chess_get_game`.
2. Upload your games. The field `session` of a game holds its review: the `session` object of a file in `analysis-cache/` in the
   data folder.
3. Set the address and the **publishable** key, then start the app from the same terminal. Or put `"supabase_url"` and
   `"supabase_publishable_key"` into `settings.json` in the data folder.

```bash
export SUPABASE_URL=https://<project-ref>.supabase.co
export SUPABASE_PUBLISHABLE_KEY=sb_publishable_...
uv run python scripts/run_web.py --serve
```

- You can filter by speed, colour, result, date (UTC days) and opening.
- A game without a review shows **Not analysed yet** and the button **Analyze**, which uses your own engine. A game you open is
  also saved in your local history. The app waits up to 20 seconds for an answer (`CHESS_SUPABASE_TIMEOUT`).
- The key stays in the app's server process. It is not sent to the page or to a paired phone, and **Settings** cannot change it.
  Never use a secret or service-role key. Anyone with your publishable key can read what the two functions return.
</details>

## For developers

<p align="center">
  <img src="docs/chess_mcp_architecture.svg" width="700" alt="Architecture: Claude Code in the terminal and the page in your browser, on this computer or a phone, talk to one Python process with the MCP server, a shared core and the web server. The core uses Stockfish, which runs as its own process, and your data folder. The web server asks Claude or your own model for the explanations">
</p>

One Python process holds the current review, the history and the web server, and runs Stockfish as a separate program. Started
by Claude Code, it is also the MCP server, and it stops itself after 24 hours without use. The page is plain HTML, CSS and
JavaScript without a build step, and all its libraries are in the repository. To review a PGN file from the terminal, give the
file and your colour (`white`, `black` or `auto`): `uv run python scripts/run_web.py my-game.pgn white`.

### Command-line tools

<details>
<summary><code>python -m server.insights</code>: reports, imports and card preparation</summary>

| Command | What it does |
| --- | --- |
| `prepare --mode scan`, `--mode safety` | Checks positions for new **No tactic** cards (up to 40 per run) or more **Safety** cards (up to 100) |
| `sync` | Reviews your new Chess.com games: looks at the newest 15, rapid only. Change this with `--max` and `--time-class`, or give it the games in a JSON file with `--games` |
| `build` | Writes a report on what costs you most to `insights/` in the data folder |
| `retag` | Adds the mistake tags to games from older versions |
| `import-review-cache <folder>` | Imports reviews saved as JSON files |
| `attempts` | Prints your answers as JSON, except those in **Tactics** and **Storm**. `--mode` is `scan`, `safety`, `deck`, `endgame`, `lines` or `books`. With `books` it also lists every problem you added, with its book, its chapter and its place there |
| `explain --fen "<FEN>" e4 e5` | Says what each move does, without the engine. FEN is the text form of a position |

```bash
DATA="<your data folder>"     # see Settings → About
uv run python -m server.insights prepare --mode scan --dry-run --data-dir "$DATA"
CHESS_ENGINE_THREADS=1 uv run python -m server.insights prepare --mode scan --data-dir "$DATA" --yes
```

- `prepare`, `sync`, `retag` and `import-review-cache` need `--data-dir`, and `--yes` for the app's own data folder. With
  `--dry-run` they only show what would happen. `build` needs neither. It writes its report into the app's data folder, or into
  the one you give with `--data-dir`.
- `prepare` and `sync` need mains power and `CHESS_ENGINE_THREADS=1`. `prepare` takes at most two engines. `sync` splits each game
  among all engines, so a higher `CHESS_ENGINE_POOL_SIZE` makes it faster. The app can read the power state only on macOS and on
  Linux computers that report their power supply. So `prepare` does not run on Windows, nor on a Linux PC without that report.
  `sync --allow-battery --max 1` works anywhere.
- `retag` and `import-review-cache` copy the history before they change it, `sync` only before it changes old entries. The
  newest 7 copies stay.
- `build`, `sync` and `import-review-cache` use rapid games unless you pass `--time-class`. `retag` always covers all games.
  `<command> --help` lists all options.
</details>

### Tests

`uv run --extra dev pytest` runs more than 3,400 tests in about a minute on a laptop. They need no Stockfish, no network and no
`claude` command. A few of them run JavaScript with Node.js and are skipped if it is missing. GitHub runs the tests on Linux,
Windows and macOS, and checks the types with `pyright`.

### Project layout

```text
Chess Coach Board.command, .bat   the start files; the two "Tintin's ..." files call them
install.sh, install.ps1           the installers; .mcp.json registers the MCP server for Claude Code
server/mcp_server.py              the tools for Claude Code; starts the web server too
server/claude_bridge.py           all requests to the AI
server/config.py, doctor.py       almost all settings and environment variables; the check of the installation
server/core/                      engine, review, history, game imports, puzzles, settings, updates
server/insights/                  mistake tags, reports, openings, progress, command-line tools
server/web/, server/data/         the web server and phone pairing; opening names and the included puzzles
frontend/                         index.html, styles.css, main.js, training.js, insights.js, notes.js, photos.js
frontend/vendor/                  libraries
scripts/                          run_web.py, build_app.sh, apply_update.py, the Stockfish download, maintenance
tests/                            Python tests, and JavaScript tests in tests/js/
docs/                             the project page, the architecture drawing and the screenshots
```

## Questions

**How do I get the `claude` command?** It is Claude Code, a program for the terminal. It is not the Claude desktop app or the
website, but it uses the same subscription. Install it, type `claude` and log in, then restart this app. More in the
[Claude Code guide](https://code.claude.com/docs/en/quickstart).

```bash
curl -fsSL https://claude.ai/install.sh | bash    # macOS, Linux
irm https://claude.ai/install.ps1 | iex           # Windows (PowerShell)
```

**Can I use the app offline?** Yes, after the first start. Loading games, the full puzzle set, the tablebase and an AI on the
internet need a connection. An AI model on your own computer does not. **Line vision** needs one now and then, for new cards.

**The page says that Stockfish was not found.** Download it from [stockfishchess.org](https://stockfishchess.org/download/),
unpack it and enter the path of the program in **Settings → Engine and AI**. If you install it with Homebrew or a Linux package
manager instead, the app finds it by itself. On Linux with an ARM processor the installer cannot download it for you.

**How do I remove the app?** Delete its folder and the data folder. If you built the macOS app, delete the app and the whole
folder `~/Library/Application Support/Chess Coach Board`. uv stays, and so does Stockfish from a package manager.

## License & credits

**[Dmitri Demler](https://github.com/DimaPdemler)** created and developed
[Tintin's AI Chess Analysis](https://github.com/Chess-analysis-mcp/tintins-chess-analysis). Chess Coach Board continues it under
a new name and is maintained by J-TKim.

This project is licensed under the **MIT License**, see [`LICENSE`](LICENSE). Third-party components keep their own licenses:

| Component | License | How it is used |
| --- | --- | --- |
| [Stockfish](https://stockfishchess.org/) | GPL-3.0 | The chess engine. A separate program, not included and not modified; the installer downloads the official build if needed |
| [python-chess](https://python-chess.readthedocs.io/) | GPL-3.0 | Python dependency: PGN, moves and board logic |
| [chessground](https://github.com/lichess-org/chessground) | GPL-3.0 | The board on the page, in `frontend/vendor/` |
| [chess.js](https://github.com/jhlywa/chess.js) | BSD-2-Clause | Chess rules on the page, in `frontend/vendor/` |
| [QR Code Generator](https://github.com/kazuhikoarase/qrcode-generator) by Kazuhiko Arase | MIT | The QR code for the phone, in `frontend/vendor/` |
| [Lichess puzzle database](https://database.lichess.org/#puzzles) | CC0 | The puzzles |
| [Lichess chess-openings](https://github.com/lichess-org/chess-openings) | CC0 | The opening names, in `server/data/eco/` |

[FastAPI](https://fastapi.tiangolo.com/), [uvicorn](https://uvicorn.dev/), [Pydantic](https://docs.pydantic.dev/) and the Python
SDK of [MCP](https://modelcontextprotocol.io/) run the server.

With thanks to the contributors **[riskydissonance](https://github.com/riskydissonance)** and
**[Leland Olney](https://github.com/JohnnyPrimus)** for the Chess.com API integration.

Trademarks (Lichess, Chess.com, Claude, Anthropic) belong to their respective owners. This is an independent project, not
affiliated with any of them.
