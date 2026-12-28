# Command line

The commands of `gomoku` and its configuration.  To install it, see the
[README](../README.md#quick-start); `uv run gomoku <command> --help` lists every
option.

## `play` — Start a game

```bash
uv run gomoku play [OPTIONS]
```

| Option | Default | Description |
|--------|---------|-------------|
| `--black NAME[,KEY=VALUE...]` | `keyboard` | Black player (brain name or alias, optionally with settings changed) |
| `--white NAME[,KEY=VALUE...]` | `random` | White player (same form) |
| `--board-size N` | from config | Board size (5–25) |
| `--config PATH` | `gomoku.toml` | Configuration file |
| `--record / --no-record` | from config | Enable game recording |
| `--record-dir PATH` | from config | Recording directory |
| `--diagnostics / --no-diagnostics` | from config | Enable per-move diagnostics |
| `--diagnostics-dir PATH` | from config | Diagnostics directory |
| `--opening-book PATH` | — | Opening book JSON file |

### Brain settings

Brain settings can be changed for one game after the brain's name,
on top of its settings in `gomoku.toml`:

```bash
uv run gomoku play --black threat,depth=8,fallback.depth=8 --white alphabeta,depth=8
```

- A dotted key reaches into a nested table: `fallback.depth=8`,
  `threats.own.split_threes=true`.
- Values are TOML values (`8`, `2.5`, `true`, `"text"`); a plain word is a
  string (`threat_search=vct`).
- Keys are checked against the brain's settings, nested tables included:
  a misspelt key (`dpeth=8`) is an error that lists the valid keys, not
  silently ignored.

The same `KEY=VALUE` parts work in the engines of `match`, `review` and
`bench`, and in `generate-book --brain`.

### Threads of the threat brain

For a single `gomoku play` game, Threat uses four breaker probe threads
when the GIL is off and Python reports at least four logical CPUs for
the process. Otherwise it uses one. AlphaBeta, the API, match and
benchmark workers keep their one-thread defaults. A TOML value for
`probe_threads` pins the count, including in older configuration files.
A per-player override such as `--white threat,probe_threads=1` takes
precedence. Use it on shared or quota-limited hosts because
`os.process_cpu_count()` cannot measure spare capacity.

## `playback` — Replay a recorded game

```bash
uv run gomoku playback <file.json> [--from-move N]
```

Navigate with `←` previous, `→` next, `q` quit.  If a companion
`<file>.diag.jsonl` file sits next to the recording (default when playing
with `--record --diagnostics`), per-move brain internals are overlaid under
each position automatically.  Games saved on the website play back too: their files
have the same format.

## `analyze` — Post-game diagnostics review

```bash
uv run gomoku analyze <file.diag.jsonl> [--json]
```

Prints per-player stats (moves, think time, avg/max depth, total nodes,
blunder count) and a table of suspect moves flagged by five heuristics
(`eval_drop`, `bypassed_top_candidate`, `time_spike`, `opp_double_four`,
`opp_forced_win`).  `--json` emits a single machine-readable document.
See [docs/DIAGNOSTICS.md](DIAGNOSTICS.md#post-game-analysis-gomoku-analyze)
for details.

## `generate-book` — Build a file-based opening book

```bash
uv run gomoku generate-book [OPTIONS]
```

Runs a configurable brain on the early-game search tree and saves an
opening book JSON file.  See
[docs/OPENING_BOOK.md](OPENING_BOOK.md#generating-a-book).

## `match` — Measure which engine is stronger

```bash
# A git revision against the working tree
uv run gomoku match --a brain=threat,rev=master --b brain=threat --games 40 --jobs 3

# Two settings of the same brain
uv run gomoku match --a brain=threat --b brain=threat,config=other.toml --games 40

# The same, with the settings on the command line
uv run gomoku match --a brain=threat --b brain=threat,pns_nodes=60000,fallback.depth=4 --games 40
```

Plays engine A against engine B over generated openings, each opening
twice with colours swapped, and reports wins, score with a 95% interval
(computed per opening pair, which cancels colour bias), the implied Elo
difference and think time per move.  An engine is
`brain=NAME[,rev=GIT_REV][,config=PATH][,KEY=VALUE...]` (`KEY=VALUE`
changes a brain setting, as in `play`): without `rev` it runs the
working tree, with `rev` that commit is exported to a per-commit cache
under the system temp directory (the first start of a revision compiles
its kernels).  Openings where either colour already has a forced win are
skipped unless `--any-openings` is given.  `--out games.json` saves every
game.  Think times are only comparable at `--jobs 1`.

## `review` — Check a change for blunders before a long match

```bash
uv run gomoku review --a brain=threat,rev=master --b brain=threat --games 6 --jobs 3
```

A quick gate to run before `match`: plays a few games between the
baseline (A) and the candidate (B), then checks every engine move with
an *oracle*, a threat-space proof-number search with a much larger
budget (`--oracle-nodes`, `--oracle-time`) running from a separate
source tree (`--oracle-rev`, by default A's revision), so a bug in the
candidate's search can't vouch for its own moves.  An older oracle,
though, cannot see a threat B newly detects, and reports B's sound wins
as unsound.  So each blunder is also re-judged by B's own search (turn
off with `--no-second-oracle`): one the two oracles disagree on is
**DISPUTED** — listed, not retried, not counted as a bug — and makes the
verdict `WARN`, to be checked by hand.  `--oracle-rev worktree` judges
everything with the working tree's search.  It flags:

| Blunder | Meaning |
|---|---|
| `missed_win` | The mover could complete five, or had a proven forced win that is disproved after its move and the reply |
| `missed_block` | The opponent threatened five on a single cell and the mover played elsewhere |
| `losing_move` | The opponent has a proven win after the move and a verified alternative leaves no win in the checked threat space |
| `unsound_proof` | The brain claimed a forced win the oracle disproves, or the oracle's own proof failed after it was followed |
| `unconverted_win` | The brain claimed a forced win (`vcf_win`, `pns_win`, `vct_win`), but a later move of its own was no win, or the game ended without its five.  Needs no oracle to spot; the report draws the position of the claim and of the break |

For a `losing_move`, the reviewer screens up to 40 alternatives. It can
use the last slot for a counterattack that creates a straight three with
both ends open. If the usual search fails, this candidate can receive
one full check even when its initial screen was inconclusive. The reviewer
also gives actual retries a full check after an inconclusive screen, if
validation time remains. Full checks enable root counterattacks. Only
`DISPROVED` for the opponent qualifies a defence within this search space.
`PROVED` rules it out and `UNKNOWN` leaves it unresolved. If no defence is
verified, the report explains the search limitation in the game notes
(JSON `validation_notes`) without counting a losing move. An older solver
without this capability cannot confirm a defence. The same check applies
to retries. Inconclusive retries without a verified success leave the
classification open (`?`) instead of assigning BUG or TUNING.

An `unconverted_win` where the oracle disproves the win at the break is a
bug (the claim was unsound); one where the oracle still proves it is
treated like a missed win.  Each blunder (except `unsound_proof`, which is
always a bug) is then
replayed with the same engine: once unchanged, then with larger
settings, cheapest first — for the threat brain a 10× PNS budget, one
more fallback ply, a doubled fallback width, and all of them together.
The first setting that finds a good move is reported as **TUNING**,
with its think-time cost. If every attempt fails conclusively, the
report labels the blunder **BUG**.

```
board: X black, O white (lower case: the move just before), ! played, * a better move
game 1, move 18: B (alphabeta, white) played I3 — losing move: the opponent then wins by force; I2 held
    decision: vcf_breaker, 0.0 s
    retried: repeat no I3 (0.0 s) | deeper no I3 (0.0 s) | wider no I3 (0.0 s) | all no I3 (0.0 s)
    => BUG: no setting tried finds a good move; the brain's logic needs a fix
        E F G H I J K L M
     10 . . . . . . O . .
      9 . . . . . . X . .
      8 . . X . X . . . .
      7 . . O O x . X . .
      6 . . O X O . . . .
      5 . . O X O . . . .
      4 . . X X O . . . .
      3 . . . . ! . . . .
      2 . . . . * . . . .

Verdict: FAIL — B has 4 blunder(s) needing a fix in the brain's code, A has 1; fix them before a long match
```

Each blunder's position is drawn as it was before the move (rows
cropped here); `--no-boards` leaves the boards out.

The verdict is `FAIL` (exit status 1) when B has more BUG blunders than
A, `WARN` when B has blunders or disputed ones, and `PASS` otherwise.  Fix a `FAIL`
before spending time on a long `match`.  `--out review.json` saves the
games, the oracle's verdict for every position and each blunder with
its retries; `--no-escalate` skips the retries.

The review in CI is described in [DEVELOPMENT.md](DEVELOPMENT.md#threat-review-in-ci).

## `bench` — Catch speed regressions

```bash
uv run gomoku bench --a brain=threat,rev=master --b brain=threat --profile 25
```

Times engine B (the candidate) against engine A (the baseline) on a fixed
set of 48 positions from self-play games (16 each from the opening, middle
and endgame; `--positions` takes another set).  The two engines alternate
on every position and each time is the median of `--repeat` runs (3), so
a noisy machine affects both alike.  The report gives total and per-phase
time, B / A, the largest slowdowns, and the positions where B plays a
**different move** — a change of behaviour, not only of speed (on a busy
machine a time limit such as `pns_time_s` can also change a move or two).
`--profile N` adds B's top N functions by self time (cProfile).

The verdict is `FAIL` (exit status 1) when B thinks more than 25% slower
(`--fail-slower`), `WARN` above 10% (`--warn-slower`), `PASS` otherwise.
In CI every pull request that touches the engine benchmarks the `threat`
and `alphabeta` brains against its base.

## Configuration

Runtime settings are managed via `gomoku.toml` with pydantic-settings.

**Priority** (highest → lowest):
1. CLI flags
2. Environment variables (`GOMOKU_*` prefix)
3. `gomoku.toml`
4. Built-in defaults

The TOML file is discovered automatically: the loader walks up from the
current working directory until it finds `gomoku.toml` or hits a project
root marker (`pyproject.toml` / `.git`).  Set `GOMOKU_CONFIG=/path/to/config.toml`
to bypass discovery and use an explicit file.

Brain aliases allow multiple configurations of the same engine:

```toml
[brains.threat_fast]
type = "threat"
pns_nodes = 10_000      # a third of the shipped threat brain's PNS budget

[brains.threat_fast.fallback]
depth = 4

[brains.alphabeta_deep]
type = "alphabeta"
depth = 6
lmr = true
```
