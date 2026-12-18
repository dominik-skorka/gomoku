# Diagnostics

Per-move diagnostics recording captures the internal decision-making of each
brain during a game.  The output is a `.diag.jsonl` file (JSON Lines) that
can be analysed after the game to understand why specific moves were chosen
and to spot blunders, missed threats, or search inefficiencies.

---

## Table of Contents

1. [Overview](#overview)
2. [Enabling Diagnostics](#enabling-diagnostics)
3. [File Format](#file-format)
4. [Data Model](#data-model)
5. [Context API](#context-api)
6. [What Brains Record](#what-brains-record)
7. [Reading Diagnostics](#reading-diagnostics)
8. [Post-game Analysis (`gomoku analyze`)](#post-game-analysis-gomoku-analyze)
9. [Playback Overlay](#playback-overlay)
10. [Configuration](#configuration)

---

## Overview

| Property | Value |
|----------|-------|
| File format | JSON Lines (`.diag.jsonl`) |
| Naming | `gomoku_{timestamp}.diag.jsonl` |
| Location | Same directory as recordings (configurable) |
| Content | Header + one JSON object per move + summary |
| Writers | `DiagnosticsRecorder` in `gomoku.diagnostics` |
| Readers | `gomoku analyze` (see below) or any JSON Lines parser (Python, `jq`, etc.) |

---

## Enabling Diagnostics

### CLI

```bash
# Enable diagnostics (saves alongside recordings)
uv run gomoku play --black threat --white alphabeta --diagnostics

# Custom output directory
uv run gomoku play --black threat --white alphabeta \
    --diagnostics --diagnostics-dir my_diags/
```

### gomoku.toml

```toml
[diagnostics]
enabled = true
directory = "recordings"
top_candidates = 10
```

### Both recording and diagnostics

When both `--record` and `--diagnostics` are enabled
and the same directory is used, the files share a timestamp so they are easy
to correlate:

```
recordings/gomoku_20260405_143012.json          ← game recording
recordings/gomoku_20260405_143012.diag.jsonl     ← diagnostics
recordings/gomoku_20260405_143012.md5sum         ← recording checksum
```

---

## File Format

The `.diag.jsonl` file uses JSON Lines — one JSON object per line:

```
{"type":"header","format_version":1,"started_at":"...","game_config":{...},"players":[...]}
{"move_number":1,"stone":1,"chosen_move":{"row":7,"col":7},"decision_path":"opening_book",...}
{"move_number":2,"stone":2,"chosen_move":{"row":6,"col":6},"decision_path":"alphabeta",...}
...
{"type":"summary","total_moves":42,"winner":1,"is_draw":false}
```

### Line types

| Line | Content |
|------|---------|
| **Header** (line 1) | Game metadata: config, players, start time |
| **Move entries** (lines 2–N) | One `MoveDiagnostics` per move |
| **Summary** (last line) | Game outcome, total moves |

---

## Data Model

### MoveDiagnostics

The central data structure, one per move:

| Field | Type | Description |
|-------|------|-------------|
| `move_number` | `int` | 1-based move number |
| `stone` | `Stone` | Which colour is moving (1=Black, 2=White) |
| `chosen_move` | `Move \| None` | The move the brain selected |
| `decision_path` | `str` | Algorithm that chose the move: `"opening_book"`, `"vcf_precheck"`, `"vcf_win"`, `"pns_win"`, `"vct_win"`, `"vcf_aware_search"`, `"vct_aware_search"`, `"block_fork"`, `"immediate_win"`, `"block_immediate_win"`, `"alphabeta"`, `"mcts"`, `"mcts_vcf_gated"`, `"single_candidate"`, `"instant_win"`, `"instant_block"`, etc. |
| `think_time_ms` | `int` | Wall-clock time the brain spent thinking (stamped by the CLI around each `get_move`) |
| `board_stones` | `list[str]` | Board state snapshot: `["B H8", "W G7", ...]` |
| `eval_before` | `float \| None` | Static evaluation before the move |
| `eval_after` | `float \| None` | Static evaluation after the move |
| `search_stats` | `SearchStats` | Algorithm statistics (see below) |
| `top_candidates` | `list[CandidateInfo]` | Top N candidate moves with scores |
| `alternative_best` | `CandidateInfo \| None` | When the chosen move is not the top-ranked candidate, the one that was ranked highest. `None` when the brain picked its own top candidate. |
| `our_threats` | `ThreatInfo` | Threats for the moving side |
| `opp_threats` | `ThreatInfo` | Threats for the opponent |
| `notes` | `list[str]` | Free-form brain annotations |

### SearchStats

| Field | Type | Description |
|-------|------|-------------|
| `depth_reached` | `int \| None` | Deepest ply searched |
| `nodes_searched` | `int \| None` | Total nodes expanded in the main search |
| `qs_nodes_searched` | `int \| None` | Nodes expanded in quiescence search (alpha-beta only) |
| `iterations` | `int \| None` | MCTS iterations / PNS iterations |
| `tt_size` | `int \| None` | Transposition table entries |
| `tt_hits` | `int \| None` | TT lookup hits |
| `tt_probes` | `int \| None` | Total TT lookups — hit rate is `tt_hits / tt_probes` |
| `time_ms` | `int \| None` | Search time in milliseconds |
| `aspiration_resets` | `int \| None` | Number of aspiration window re-searches |

### ThreatInfo

| Field | Type | Description |
|-------|------|-------------|
| `four_threats` | `int` | Number of four-threats detected |
| `three_threats` | `int` | Number of three-threats detected |
| `vcf_result` | `str \| None` | `"win"` or `"loss"` if VCF found a result |
| `vct_result` | `str \| None` | `"win"` or `"loss"` if VCT found a result |

### Reading tactical results

AlphaBeta records an emergency move in `notes` when time runs out before
a completed result. If the search exhausts its deadline, optional analysis
such as candidate ranking may be absent. An incomplete ranking is discarded.

Threat records the side and search in free-form `notes`. For example,
`Opponent PNS: UNKNOWN` means that the search ended without a resolution.
This includes cancellation in the middle of an expansion. A cancelled
breaker probe is unproven, even when some replies have been checked.
`DISPROVED` excludes a win in the configured threat space only. A
`skipped` note means the material filter bypassed the search. VCF reports `disabled` when the corresponding
attack space excludes fours. Otherwise, VCF and
VCT misses report the depth horizon. A missing note or a null result
field alone does not establish which searches ran.

A `threat_timeout` decision records an emergency move when the deadline
expires before fallback. A completed defence keeps its tactical path.
`threat_reserved_fallback` means AlphaBeta returned a move after tactical
expiry. `threat_fallback_timeout` records an emergency during timed
fallback. Review counts both emergency paths and excludes a successful
reserved fallback.
The notes retain the underlying fallback path, interrupted breaker
classification or ranking, and whether a probe was inconclusive.

The `pns_win` and `vct_aware_search` decision paths keep their existing
names. The latter can follow an opponent PNS proof. Proofs depend on
the configured defender replies. When interpreting a review warning,
compare the oracle's search space with the engine's before concluding
that a proof was invalid.

### CandidateInfo

| Field | Type | Description |
|-------|------|-------------|
| `move` | `Move` | The candidate move |
| `score` | `float` | Score for this candidate (units depend on `score_type`) |
| `score_type` | `str` | How to interpret `score`. One of: `"eval"` (heuristic eval — alpha-beta), `"winrate"` (average value ∈ [0,1] — MCTS), `"visits"` (raw visit count), `"priority"` (prior / ordering score). Default: `"eval"`. |

---

## Context API

Brains detect an active diagnostics context via a `ContextVar` and populate it
during `get_move()`:

```python
from gomoku.diagnostics import current_move_diagnostics

diag = current_move_diagnostics()
if diag is not None:
    diag.decision_path = "vcf_win"
    diag.chosen_move = move
    diag.notes.append("VCF found forced win at depth 12")
    diag.search_stats = SearchStats(
        depth_reached=12,
        nodes_searched=5000,
        tt_hits=128,
        tt_probes=2048,
        time_ms=45,
    )
    diag.our_threats = ThreatInfo(four_threats=2, vcf_result="win")
```

### Lifecycle

1. **`begin_move()`** — the CLI creates a `MoveDiagnostics` and sets it as the
   active context (via `set_move_diagnostics()`).
2. **Brain runs** — the brain detects the context via
   `current_move_diagnostics()` and populates fields.
3. **`end_move()`** — the CLI clears the context and appends the entry to the
   `.diag.jsonl` file.

This design is non-intrusive: brains that don't check for diagnostics
work unchanged, and brains that do still run `current_move_diagnostics()`
(a single `ContextVar.get()` call returning `None`) plus one monotonic
timer read per `get_move` — measured at well under a microsecond on a
modern laptop, so the cost is negligible relative to the search itself.
There is no per-node or per-move dictionary keeping diagnostics state
warm when they're disabled.

---

## What Brains Record

| Brain | Decision paths | Stats recorded |
|-------|---------------|----------------|
| **ThreatBrain** | `"immediate_win"`, `"block_immediate_win"`, `"vcf_win"`, `"pns_win"`, `"vct_win"`, `"vcf_aware_search"`, `"vct_aware_search"`, `"block_fork"`, `"threat_timeout"`, `"threat_reserved_fallback"`, `"threat_fallback_timeout"`; falls through to the alpha-beta paths below | Threats, VCF/VCT results, PNS nodes, fallback depth |
| **AlphaBetaBrain** | `"opening_book"`, `"alphabeta"`; root VCF pre-check: `"instant_win"`, `"vcf_win"` (own forced win), `"vcf_breaker"`, `"vcf_block_no_breaker"` (defences against the opponent's VCF).  Recordings from earlier versions show `"vcf_precheck"` for all four | TT size / hits / probes, depth, main and QS nodes, aspiration resets, top candidates (`score_type="eval"`), `alternative_best`, our/opp threats |
| **MCTSBrain** | `"mcts"`, `"mcts_vcf_gated"`, `"single_candidate"`, `"instant_win"`, `"instant_block"` | Iterations, root visits (`nodes_searched`), top candidates as average-value winrates (`score_type="winrate"`), `alternative_best` |

### AlphaBeta candidate scores and node counts

After a main search, AlphaBeta scores every move from the applicable root
generator after symmetry reduction, before any search ordering, pruning or
branching cap. It evaluates the resulting position from the mover's
perspective and keeps up to the configured number of moves (ten by default)
in descending static score order.
Ties retain generator order. This extra scoring runs only with diagnostics
enabled. The search can choose a different move after looking ahead.
In that case `alternative_best` records the first static candidate.

Main and quiescence node counters reset at the start of each decision.
A book hit or tactical shortcut that bypasses the main search leaves both
at zero, even when the same brain instance just completed a search.

---

## Reading Diagnostics

For day-to-day use prefer [`gomoku analyze`](#post-game-analysis-gomoku-analyze),
which consumes the same file and produces per-player stats plus a list of
suspect moves.  The raw recipes below are still useful for custom queries.

### Python

```python
import json
from pathlib import Path

lines = Path("recordings/gomoku_20260405_143012.diag.jsonl").read_text().splitlines()
header = json.loads(lines[0])
moves = [json.loads(line) for line in lines[1:] if not line.startswith('{"type":"summary"')]
summary = json.loads(lines[-1])

# Find moves where the brain fell back to plain alpha-beta
fallbacks = [m for m in moves if m["decision_path"] == "alphabeta"]
print(f"{len(fallbacks)} moves used alpha-beta fallback")
```

### jq (command line)

```bash
# List all decision paths
cat recordings/*.diag.jsonl | jq -r 'select(.decision_path) | .decision_path' | sort | uniq -c

# Find moves with high think time
cat recordings/*.diag.jsonl | jq 'select(.think_time_ms > 5000)'

# Show threat landscape for a specific move
cat recordings/*.diag.jsonl | jq 'select(.move_number == 15)'

# TT hit-rate per move (alpha-beta only)
cat recordings/*.diag.jsonl | jq 'select(.search_stats.tt_probes) |
    {m:.move_number, hit_rate:(.search_stats.tt_hits / .search_stats.tt_probes)}'
```

---

## Post-game Analysis (`gomoku analyze`)

The `gomoku analyze` subcommand parses a `.diag.jsonl` file and reports
per-player statistics plus a list of suspect moves:

```bash
uv run gomoku analyze recordings/gomoku_20260405_143012.diag.jsonl

# Machine-readable output for further scripting
uv run gomoku analyze recordings/gomoku_20260405_143012.diag.jsonl --json
```

### Flagging heuristics

Each move is checked against five independent heuristics.  A move is
flagged when **any** of them fires and all matching reasons are recorded.

| Reason | Fires when | Default threshold |
|--------|-----------|-------------------|
| `eval_drop` | Your own `eval_after` dropped sharply versus your previous move | ≥ 500 eval units |
| `bypassed_top_candidate` | `alternative_best` outscored the chosen move by a wide margin (only when `score_type == "eval"`) | ≥ 500 eval units |
| `time_spike` | Think time spiked compared to this player's running average | ≥ 2× average and ≥ 200 ms |
| `opp_double_four` | Opponent has ≥ 2 four-threats after your move and you did not pick a `"block_*"` decision path | — |
| `opp_forced_win` | The opponent's `vcf_result` or `vct_result` is `"win"` | — |

Thresholds live as module constants in `gomoku_cli.analyze`
(`BLUNDER_EVAL_DROP`, `ALTERNATIVE_GAP`, `TIME_SPIKE_FACTOR`,
`TIME_SPIKE_MIN_MS`) — edit them in place if you need different sensitivity.

### Report shape

The `--json` form serialises an `AnalysisReport`:

```json
{
  "path": "recordings/gomoku_20260405_143012.diag.jsonl",
  "header": { ... },
  "summary": { ... },
  "total_moves": 42,
  "player_stats": {
    "Black": {
      "provider": "threat",
      "moves": 21,
      "total_think_ms": 4210,
      "avg_think_ms": 200.5,
      "total_nodes": 128500,
      "max_depth_reached": 6,
      "avg_depth": 4.1,
      "blunders": 1
    },
    "White": { ... }
  },
  "flagged": [
    {
      "move_number": 27,
      "stone": "Black",
      "decision_path": "vcf_aware_search",
      "reasons": ["eval_drop", "opp_double_four"],
      "details": { "eval_drop": 820.0, "opp_fours": 2 }
    }
  ]
}
```

---

## Playback Overlay

When a `.diag.jsonl` file sits next to a `.json` recording (default layout
from `--record --diagnostics`), `gomoku playback` auto-loads it and renders
a compact diagnostics overlay under each move:

```bash
uv run gomoku playback recordings/gomoku_20260405_143012.json
```

The overlay shows:

- `path=<decision_path>`, `depth`, `nodes`, `tt_hits/tt_probes (rate%)`,
  `iters`, `search_ms`, and the `eval_before → eval_after` swing.
- A `threats:` line summarising own/opponent four- and three-threat counts
  when either is non-zero.
- A `top:` line listing the first five candidates (move=score).
- An `alt-best:` line whenever `alternative_best` is set — i.e. the brain
  picked something other than the top-ranked candidate.

Pass an explicit diagnostics path via the `run_playback()` Python API when
the companion file lives elsewhere.

---

## Configuration

### Settings model

```python
class DiagnosticsSettings(BaseModel):
    enabled: bool = False
    directory: Path = Path("recordings")
    top_candidates: int = Field(default=10, ge=1, le=50)
```

### gomoku.toml

```toml
[diagnostics]
enabled = false          # Set to true for always-on diagnostics
directory = "recordings" # Output directory
top_candidates = 10      # Max candidate moves to record per entry
```

AlphaBeta ranks all generated root candidates before recording the first
`top_candidates` entries (default 10, range 1–50). Shorter lists are kept
in full. Shortcuts such as opening-book moves can skip the ranking.
This limit does not affect search width (`max_candidates`), move selection
or `alternative_best`.

For AlphaBeta, CLI play and match/review workers use the session limit
unless the brain alias sets its own `top_candidates`. An explicit CLI
override such as `alphabeta,top_candidates=3` takes precedence over both.

### CLI flags

| Flag | Description |
|------|-------------|
| `--diagnostics` / `--no-diagnostics` | Override config setting |
| `--diagnostics-dir PATH` | Override output directory |

## Replaying missed Threat wins under the API deadline

Run from the repository root in a clean checkout. Use a free-threaded interpreter
and record the host, CPU allocation and any concurrent load with the result.

```bash
UV_PYTHON=3.14t uv sync --frozen --all-packages
LOGFIRE_IGNORE_NO_CONFIG=1 UV_PYTHON=3.14t uv run --frozen python scripts/diagnose_missed_wins.py > /tmp/missed-wins.jsonl
```

The ten lines in `scripts/missed_wins.txt` contain archive IDs, a prefix
(Black first), the historical move and a reference win, separated by pipes.
The first ID identifies a case in the output. Its original thread count is
independent of the current run's `threads`. Each ID gives threads, game and
move, with numbering starting at one. Game 52 is the L7 versus I7 example.

After a metadata line and one unrecorded warm-up per thread count, the runner
emits ten isolated reference searches (200,000 nodes, 30 s) interleaved with
120 timed decisions. For each prefix it runs three repetitions at 1 and 4
probe threads, alternating the order of the 120,000 and 200,000 node ceilings
between repetitions. The API profile shares 2 s across the entire decision.
Each call starts with a new brain. Game 52 includes 12 additional controls
with `enabled=false`, disabling only the PNS trace. Pair controls by case,
repeat, threads and nodes. Never infer overhead from a single timed move.

The metadata includes resolved settings for all four configurations.
The decision rows give the final move, path, emergency flag and elapsed
seconds. Bind a fresh `PNSTrace` to `own_pns_trace` for one decision and
reset the token afterwards as in the script. Only the attacker's own PNS
writes the trace. Opponent probes and fallback work are excluded.

- `nodes` counts distinct table entries including the root and partial
  expansions. An expansion can cross the ceiling. `iterations` counts loop
  entries, including a final interrupted selection.
- `stage_limit` is the requested PNS allowance. `parent_limit` is tactical
  time available on entry, excluding the fallback reserve. The smaller
  allowance applies. `remaining` is sampled at solver exit. Use
  `defence_seconds` for the actual tactical time available after control
  returns to Threat, including the cost of restoring the board and releasing
  the graph. Isolated probes have no defence stage. Unbounded times are null. All times are seconds on a monotonic clock.
- `SKIPPED` means own PNS was never entered. `solved` covers PROVED and
  DISPROVED within the configured threat space. `wins` lists proved root
  children found by search, or the immediate winning move returned at a
  solved leaf. Search can stop at the first proof. Other moves can also win.
- For UNKNOWN, `reasons` records limits observed at exit. These include
  `stage_deadline`, `parent_deadline`, `cancelled`, `node_limit` and
  `iteration_guard` (four times the node ceiling). Keep simultaneous reasons
  together. `unresolved` records an unknown cause. UNKNOWN cannot disprove a win.

Compare the trace with the final path. A fallback can select a reference win
without proving it. A reference mismatch alone cannot establish a loss.
Use fixed-work tests for correctness and repeated samples for timing.

## Replay a claimed win through the first break (#227)

Run in a dedicated process at the repository root with default settings.
The runner temporarily replaces two internal PNS functions during isolated
calls. Never import and run it alongside live searches in the same process.

```bash
unset GOMOKU_CONFIG
UV_PYTHON=3.14t uv sync --frozen --all-packages
LOGFIRE_IGNORE_NO_CONFIG=1 UV_PYTHON=3.14t uv run --frozen python -m scripts.diagnose_lost_wins > lost-wins.jsonl
```

The five rows of `scripts/lost_wins.txt` contain observation IDs
(threads/game/break ply), moves before the break, the recorded break move
and the earlier claim ply. Plies start at 1. Black starts on a 15×15 board
with A1 at (0, 0). After a metadata line, expect 17 attacker turns for
seven observations. Replay always advances by the recorded moves.

1. Compare `decision` (API profile, 2 s shared, 120,000 nodes, indicated
   probe threads) with `fresh` (isolated PNS, 200,000 nodes, 30 s). At the
   claim, require a proved edge for the recorded attack. The reconstructed
   graph is evidence about this replay. The original graph was not saved.
2. Follow `edge` through each recorded attack and `reply`. Only `covered`
   continues the original proof. An absent edge can reflect a terminal
   shortcut or selective generation. It does not refute the claim. A new
   proof on a later turn cannot retrospectively establish coverage.
3. At each subsequent turn, `retry` re-solves the first proved continuation
   in `hints` with the same isolated limits as `fresh`. Only the root
   attack list is filtered. All replies and later attacks use the ordinary
   solver. `bounded` repeats that test with 120,000 nodes and the smaller
   of the observed stage and parent allowances in a new call. This models
   the PNS window alone and excludes retrieval and fallback costs.
4. Check `played_check` at the break even if another move was found.
   A missing win path in the game log can coexist with a proved move.
   `NOT_TESTED` means the root generator was bypassed or omitted that move.
   Exhaustion before generation preserves UNKNOWN and its budget reason.
   A null probe means no applicable test. Compare nodes and elapsed seconds
   only for matching positions and budgets. The node ceiling is checked
   between expansions and can be exceeded by the final batch.

Treat a saved move only as a hint. Require the exact board, side, rules,
threat settings and solver version, a covered sequence of legal moves and
a fresh proof within the remaining shared budget. Discard unmatched hints.
Keep UNKNOWN distinct from a scoped disproof. The same solver performs both
searches, so neither is an independent game-theoretic certificate.

## Compare PNS root ordering (#231)

Use a dedicated process and the same clean environment as for #227.
Avoid other benchmarks while collecting timings.

```bash
unset GOMOKU_CONFIG
UV_PYTHON=3.14t uv sync --frozen --all-packages
LOGFIRE_IGNORE_NO_CONFIG=1 UV_PYTHON=3.14t uv run --frozen python -m scripts.compare_pns_ordering > ordering.jsonl
```

The runner groups the seven fixture IDs into five distinct histories. It
solves each claim once (200k nodes, 30 s), follows only proved edges for
the actual moves and uses the first legal proved continuation at the break.
This assumes a hint is available. Reconstruction time is excluded and no
proof, score or table is reused by the timed decisions.

After warm-up, each position runs all six permutations of A/B/C for
each API probe setting (1T, 4T), alternating which setting starts. Every
trial uses a fresh Threat instance, 2 s shared and 120k own PNS nodes.
The hooks operate only during traced own PNS, on the root attack list.
They are process-wide while installed. Never run other searches concurrently
in this process.

- A keeps the generated order with the same instrumentation.
- B moves the first occurrence of the hint to the front, preserving the
  remaining order and multiplicity. It changes tie breaking only.
- C keeps just the hint at the root as a diagnostic control. A negative
  result here cannot rule out other wins. This control is unsuitable as
  a replacement for full search.

Read one metadata row, five reconstruction rows and 180 decision rows.
The first ID labels a history. Use the separate `threads` field for the
actual profile. A null `rank` means no eligible hint reached the generator,
including a skipped search. Such trials retain baseline behaviour. Report
them separately. Rank 1 is a no-op for B. A proof counts only when the
fresh trace says PROVED, even if a fallback selects the same move.

Pair on (case, threads, repeat). Count transitions into and out of PROVED
relative to A. Inspect the move and path as well as the status. Compare
median nodes and median and nearest-rank p95 seconds for total decision
(`elapsed`) and own search (`trace.elapsed`). Include timeouts. Do not
interpret lower node counts at timeout as less work to a proof. These
selected positions and repeated timings cannot establish Elo or predict
the hit rate of a live cache.

## Audit quiet replies after breaker decisions (#78)

Run offline from the repository root. Verification can take several minutes.
Keep all three files from the same run. Timed decisions may vary with load.

```bash
unset GOMOKU_CONFIG
export UV_PYTHON=3.14t LOGFIRE_IGNORE_NO_CONFIG=1
uv sync --frozen --all-packages
audit_quiet() { uv run --frozen python -m scripts.audit_quiet_replies "$@"; }
audit_quiet replay > replay.jsonl
audit_quiet screen replay.jsonl > screen.jsonl
audit_quiet verify screen.jsonl > verify.jsonl
audit_quiet report replay.jsonl screen.jsonl verify.jsonl
audit_quiet controls
audit_quiet alternatives 4T/46/11
audit_quiet inspect 4T/46/11 D2
```

The input is fixed in `scripts/quiet_sample.txt`. From the #220 local
Threat matches (57bead33 vs 987bfc1c, seed 1, 150 games per probe profile),
take 1T then 4T, ascending game index then ply, excluding seven opening
moves. Keep the 2,838 recorded vcf_aware_search and vct_aware_search
decisions. Use CPython 3.14.10t `random.Random(78).sample(pool, 120)`.
Rows contain profile / zero-based game / one-based ply, recorded path and
moves **including** the historical choice. Replay the prefix without that
last move on a 15×15 board, Black first. Sampling is by decision, so a
prefix may occur twice. The original #78 sample cannot be reconstructed
from the published examples alone.

- Replay uses four workers with fresh Threat instances, the API profile
  (2 s shared, 120k nodes) and the recorded probe thread setting. The two
  H9 controls precede the sample. Keep path changes separate.
- Screen the current choice. Rank radius-two replies by static score and
  exclude four and straight live-three attacks as in the default space.
  Test the first three by giving the opponent another turn after each
  setup (2k nodes, 50 ms each). This hypothetical turn can raise an alarm
  even when the defender wins immediately. Screen seconds include ranking
  and quick calls, excluding the offline reference probe.
- The reference uses 200k nodes and 15 s per call. Check for an existing
  opponent proof after the breaker with root counterattacks enabled.
  PROVED and UNKNOWN are separate groups. Only DISPROVED enters verification.
- Verify every shortlisted reply regardless of quick status. Check a
  defender five first. Require an attacking proof after the hypothetical
  extra turn and after **every legal answer**, including distant cells,
  with root counterattacks enabled after each answer. Stop on the first
  failed or inconclusive requirement. UNKNOWN leaves the reply unresolved.
  One fully verified reply suffices to classify a decision as quiet.
  A scoped negative for every tested setup covers only the shortlist.
- For each hit, use alternatives to probe all radius-two replacements.
  Inspect a scoped negative against its ranked quiet candidates until a
  verified loss or exhaustion of the list. An unresolved setup precludes
  certifying the alternative unless separately resolved. Controls include
  historical replies even when no longer quiet (null rank).

The audit uses the same selective solver throughout. It cannot certify
game-theoretic wins, determine what the opponent actually played, or turn
a detected vulnerability into an avoidable loss without an alternative.
Screening is additional offline work. No extra time is granted to the brain.

## Compare forcing counter-fours (#78)

Run in a dedicated process. The experiment temporarily patches process-wide
brain methods and must not run alongside other decisions in that process.
Use the same environment and archived sample as the quiet audit above.

```bash
unset GOMOKU_CONFIG
export LOGFIRE_IGNORE_NO_CONFIG=1
uv run --frozen python -m scripts.compare_counter_fours > pairs.jsonl
uv run --frozen python -m scripts.compare_counter_fours check pairs.jsonl > checks.jsonl
```

Exclude the metadata and four explanatory warmups (4T/46/11 replayed
with one and four threads). Compare A (instrumented baseline) with B for
each case, alternating AB and BA. B stably promotes existing scored moves
that create an own four with a specified block, respecting split-four
settings. It also admits those moves to the short VCT screen alongside
opponent attack cells. Both changes use the existing shared deadline.
A screen negative can end probing early. Timing alone can change choices.

The second command requires the complete ordered sample. It audits both
distinct decisions for changed pairs and rechecks the five earlier hits,
even on agreement. After a reference DISPROVED, check the top three quiet
replies, previous hits still quiet and the immediate block if present.
Use the quiet audit proof criteria above. Distinguish forced blocks from
quiet setups. Absence of a proof on this list does not establish safety.
