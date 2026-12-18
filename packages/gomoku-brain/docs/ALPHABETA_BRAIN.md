# Alpha-Beta Brain — Negamax with Advanced Search Techniques

A **general-purpose** Gomoku brain that uses negamax with alpha-beta pruning,
enhanced with eight improvements: Zobrist transposition table, iterative
deepening, quiescence search, principal variation search, history heuristic,
aspiration windows, futility pruning, and evaluation caching.

---

## Table of Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Zobrist Hashing & Transposition Table](#zobrist-hashing--transposition-table)
4. [Iterative Deepening](#iterative-deepening)
5. [Move Ordering](#move-ordering)
6. [Principal Variation Search](#principal-variation-search)
7. [Quiescence Search](#quiescence-search)
8. [Aspiration Windows](#aspiration-windows)
9. [Futility Pruning](#futility-pruning)
10. [Evaluation Cache](#evaluation-cache)
11. [Parameters](#parameters)
12. [Example Scenarios](#example-scenarios)
13. [Configuration & Usage](#configuration--usage)
14. [Brain Comparison](#brain-comparison)

---

## Overview

| Property        | Value                                             |
| --------------- | ------------------------------------------------- |
| Brain name      | `alphabeta`                                       |
| Algorithm       | Negamax + alpha-beta + 8 enhancements             |
| Default depth   | 4                                                 |
| Strength        | Strong positional / general play                  |
| Best at         | Mid-game positions without clear forcing sequences |

The brain evaluates all candidate moves up to a fixed depth using pattern-based
evaluation with fork detection.  The eight enhancements reduce the number of
nodes searched by orders of magnitude compared to plain negamax.

Its selective policies (futility, branching cap, ordering, extensions,
LMR, quiescence) and what each must never prune are recorded, together
with the proof scope of tactical results, in
[ADR 0001](../../../docs/adr/0001-tactical-search-contracts.md).

### Root VCF pre-check

With `vcf_depth` > 0 (class default 0; `gomoku.toml` sets 20), the brain
runs VCF at the root before the main search (`alphabeta_root.root_vcf`):

- its own VCF win is played at once;
- if the opponent has a VCF, the root moves are restricted to its
  breakers (only the durable ones, when any exist).  With `vcf_breaker_pns_nodes` > 0 they
  are probed best evaluation first with a threat-space PNS for the
  opponent: the first `DISPROVED` breaker is played, else the best one
  whose probe ran out of budget (`UNKNOWN`), else the evaluation's pick.

`DISPROVED` means no forced win **in the opponent's threat space**: a
scoped negative, not a proof that the breaker is safe (quiet moves are
outside the threat space).  A probe that runs out of budget or is stopped
proves nothing. The root maps these two outcomes to
`Verdict.NO_WIN_IN_SCOPE` and `Verdict.UNPROVEN`, respectively.
A VCF miss only covers its configured depth. Selective PNS can
short-circuit the main search only with a proved move.

### Move timing

Both shipped profiles (`alphabeta` and `alphabeta_depth_6`) set
`time_limit_s = 120` for CLI play. The API clamps this field to 10 s
by default (`api.max_time_limit_s`). A search limit of zero disables
the CLI deadline but still receives a positive API cap. Setting the API
cap itself to zero disables clamping.

AlphaBeta starts a monotonic deadline before opening lookup and root VCF.
All breaker probes share a local cap of `vcf_breaker_time_s` (2 s in both
profiles), clipped to the remaining move time even with multiple workers.
Selective PNS gets the smaller of 5 s and half the remaining time. Both
stage caps still apply when the move limit is zero.

Iterative deepening, shallow nodes, quiescence and recursive VCF check
the same budget. An interrupted iteration leaves the last completed
move intact. During root defence the engine can still block a known
threat or use a classified breaker. Without a result it takes an immediate
win, blocks an immediate loss or plays a legal cell nearest the centre.

PNS checks cancellation while generating children, during nested VCF
and before backpropagation. A partial expansion yields `UNKNOWN`.
The limit is cooperative. JIT compilation or a running kernel can finish
late. The engine waits for running probes before returning.
As Threat's fallback, AlphaBeta inherits the remaining move time. A positive
local limit can only shorten it.

### Experimental defensive search (#141)

`defence_policy` defaults to `baseline`. The experiment is configured via
CLI or TOML and excluded from API request overrides. Compare at the same
move limit with one probe thread, for example:

```bash
uv run gomoku bench --a brain=alphabeta,time_limit_s=2,probe_threads=1 \
  --b brain=alphabeta,time_limit_s=2,probe_threads=1,defence_policy=constrained --repeat 3
```

The alternatives apply only to multiple VCF breakers. They prefer durable
breakers in static order and retain temporary breakers. They run probes
serially even if a larger probe pool is configured. A scoped PNS negative
ends the loop. A proved opponent win rules out that move while alternatives
remain. If all lose, play the first ranked breaker. An unvisited move is
unresolved, like an interrupted probe.

| Policy | Treatment of unresolved defences |
| --- | --- |
| `baseline` | Existing selection, probes limited by the brain's own settings. |
| `fixed` | Use 30,000 nodes per candidate and return the first unresolved move. |
| `adaptive` | Recheck the leading unresolved move with 30,000 nodes when there is another choice. Switch to the next only on proof of loss. |
| `constrained` | Run iterative deepening among the remaining candidates with a fresh transposition table. Only the root is restricted. |

Adaptive and constrained use up to 60% of the remaining breaker stage
for the initial probes, capped at 10,000 nodes each or the configured
allowance if smaller. A zero allowance disables these probes. The fixed
control deliberately overrides the node count. All stages obey the move
deadline and `vcf_breaker_time_s`. Unused time carries forward. A timeout
returns the last completed depth or the first retained defence. The
constrained root skips the branching cap and futility pruning. Child nodes
use ordinary search. No opening or root VCF precheck is repeated.

For DEF-01, record the chosen move separately from the opponent's PNS
result. A choice of J5 alone does not establish safety. See the
[experiment and decision criteria](https://github.com/dominik-skorka/gomoku/issues/141).

### Selective root PNS

After both VCF checks return no move, `selective_pns_nodes > 0` enables
one additional proof search. It requires two distinct moves creating a
live straight three and at least one opponent four-threat move (including
split fours). These counterattacks can consume the extensions before
alpha-beta reaches the winning continuation. The filter can miss wins.
It only decides whether to start PNS, which searches its usual threat space.

Only a `PROVED` result with a move short-circuits the search (`pns_win`).
Otherwise iterative deepening starts normally. See [Move timing](#move-timing)
for the shared deadline and probe budget. Only the shipped depth-4
profile enables this probe. The depth-6 profile and Threat fallback
leave it off.

In [#195](https://github.com/dominik-skorka/gomoku/issues/195#issuecomment-7650670754),
White's I8 survives the root cap but loses to H8 in the depth-4 evaluation.
The independently checked strategy after I8 includes a split four and a
later live three beyond the ordinary quiescence search.

---

## Architecture

```
get_move()
│
├── Opening book, root VCF checks, optional selective PNS
│
├── Create shared state: TT, history table, eval cache
│
└── Iterative deepening: d = 1 .. max_depth
    │
    ├── Aspiration window (narrow α/β from previous score)
    │   └── Re-search on fail-low / fail-high
    │
    └── _alphabeta(board, depth, α, β, stone, ...)
        │
        ├── TT probe → exact/bound cutoff or best-move hint
        │
        ├── Candidate generation (radius-2 of occupied)
        │
        ├── Urgent move fast path (instant win / forced block)
        │
        ├── Move ordering (depth ≥ 3):
        │   TT move → killers → eval + history sorted
        │
        ├── Move ordering (depth < 3):
        │   TT move → killers → mover's fours → pattern priors
        │
        ├── For each candidate (capped at 20; at depth < 3 the
        │   mover's fours are never cut):
        │   │
        │   ├── Futility pruning (depth = 2, non-first quiet moves;
        │   │   forcing moves exempt)
        │   │
        │   ├── Terminal check (five-in-a-row)
        │   │
        │   ├── depth ≤ 1 → quiescence search
        │   │
        │   └── depth > 1 → PVS:
        │       ├── First move: full window [-β, -α]
        │       └── Rest: zero-window scout [-α-1, -α]
        │           └── Re-search on fail-high
        │
        ├── Killer + history update on β-cutoff
        │
        └── TT store (EXACT / LOWER / UPPER)
```

---

## Zobrist Hashing & Transposition Table

### Zobrist hashing

Each (row, col, stone) triple has a pre-computed random 64-bit key.  A special
`SIDE_KEY` distinguishes Black-to-move from White-to-move positions.

The full board hash is the XOR of all placed stones' keys, XORed with
`SIDE_KEY` if White is to move.  After placing a stone, the hash is updated
incrementally in O(1):

```python
new_hash = old_hash ^ TABLE[row][col][stone_index] ^ SIDE_KEY
```

The random table is seeded deterministically (`0x60_0C0E_2026`) so hashes are
stable within a process.

### Transposition table

A dict-based transposition table stores previously searched positions:

| Field       | Description                                  |
| ----------- | -------------------------------------------- |
| `key`       | Full Zobrist hash (collision detection)      |
| `depth`     | Search depth of the stored result            |
| `score`     | Evaluation score                             |
| `flag`      | Bound type: `EXACT`, `LOWER`, or `UPPER`     |
| `best_move` | Best move found at this position             |
| `ext_left`  | Remaining threat extensions at node entry    |

**Replacement policy:** depth-preferred — an entry is only overwritten if the
new search is at equal or greater depth.

**Probe logic:** A score requires both stored depth ≥ requested depth and
equal `ext_left`. Extensions apply only to qualifying moves at depth ≥ 2,
so even equal sums of depth and allowance can give different horizons.
For a compatible entry:

- `EXACT` → return immediately (no search needed).
- `LOWER` → tighten α (`alpha = max(alpha, stored_score)`).
- `UPPER` → tighten β (`beta = min(beta, stored_score)`).
- If α ≥ β after tightening → cutoff.

A shallower entry or one with a different allowance supplies only a move
hint. This can affect candidate selection and late move reductions. Hit
counters include these position matches. Search reads the internal record
directly. The five-field `TTEntry` returned by `probe` requires a matching
allowance (default zero).

Winning scores use `100_000 + depth` at the winning node, negated on each
return. A deeper compatible entry keeps its original score. Reuse can thus
differ from a fresh shallower search, including the depth bonus.

---

## Iterative Deepening

Instead of searching directly at the target depth, the brain searches at
increasing depths 1, 2, ..., `max_depth`:

```
d=1:  fast, seeds TT with best-move info
d=2:  uses TT from d=1, better ordering
d=3:  uses TT from d=2, even better ordering
d=4:  final search, excellent move ordering from accumulated TT
```

### Properties

- The TT, history table, and eval cache are **shared** across all iterations,
  so information accumulates.
- Killer tables are **reset** each iteration because they are depth-relative.
- An **early exit** triggers if a proven win (score ≥ 100,000) is found.
- The overhead of re-searching shallower depths is small because each depth
  level expands the tree exponentially — d=1 through d=3 combined cost much
  less than d=4 alone.

---

## Move Ordering

Good move ordering is critical for alpha-beta efficiency.  Moves are sorted
in priority order:

| Priority | Source           | Rationale                                     |
| -------- | ---------------- | --------------------------------------------- |
| 1        | TT best-move    | Best move from a previous (shallower) search  |
| 2        | Killer moves     | Moves that caused β-cutoff at this depth      |
| 3        | Eval + history   | `evaluate_board()` + history heuristic score  |

This evaluation-based ordering is applied at depth ≥ 3
(`eval_ordering_depth`).  Shallower nodes are the bulk of the tree, where
evaluating every candidate costs more than it saves.  They rank
candidates with one pattern-prior kernel (`compute_priors`, shared with
MCTS) instead:

| Priority | Source           | Rationale                                     |
| -------- | ---------------- | --------------------------------------------- |
| 1        | TT best-move    | Best move from a previous (shallower) search  |
| 2        | Killer moves     | Moves that caused β-cutoff at this depth      |
| 3        | Mover's fours    | Straight or split (`XXX_X`, `XX_XX`); can win outright |
| 4        | Pattern priors   | Consecutive stones extended or blocked        |

The priors count consecutive stones only, so they rank a split four low.
Since #160 the mover's fours (`_own_four_moves`, the same test as
`_makes_four_threat_move`, one kernel call per node) go ahead of the
priors, and the branching cap never cuts them: a node keeps its first
`max_candidates` moves plus any four beyond them.  Before, a split four
ranked past the cap was never searched, so a node whose only win was that
four returned a false upper bound.  Blocks of an opponent four need no
promotion: they are the urgent move, searched first.  Exact threes are not
promoted; a three ranked past the cap is still cut (a heuristic loss, not
a proof).

### Killer heuristic

When a move causes a beta-cutoff, it is stored as a "killer" at that depth.
Two slots per depth (LRU replacement).  Killers are tried right after the TT
move because they recently worked well at the same depth.

### History heuristic

A shared table `(stone, row, col) → cumulative_score` tracks how often each
move causes cutoffs.  On every beta-cutoff, the move's score is increased by
`depth²` (deeper cutoffs are more valuable).  The history score is added to
the evaluation score during move sorting.

The history table is shared across iterative deepening iterations, so moves
that consistently cause cutoffs at multiple depths accumulate high scores.

---

## Principal Variation Search

PVS assumes the first move (after ordering) is the best.  It searches with
three strategies:

| Move index | Window           | Rationale                           |
| ---------- | ---------------- | ----------------------------------- |
| `i = 0`   | `[-β, -α]`      | Full window — find true score       |
| `i > 0`   | `[-α-1, -α]`    | Zero-window scout — prove ≤ α      |
| Re-search  | `[-β, -score]`  | Scout failed high → full re-search  |

The zero-window search is much cheaper because it only needs to prove the move
is *not* better than alpha.  Most of the time, the first move *is* the best,
and all scouts confirm this quickly.

---

## Quiescence Search

At leaf nodes (depth ≤ 1), instead of returning a static evaluation, the brain
extends the search for **forcing moves** — specifically four-threats (creating
or blocking four-in-a-row):

```
_quiesce(board, α, β, stone, qs_depth, forced_left = _MAX_QS_FORCED_PLIES):
    if stone has a winning cell: return WIN            # own win first
    if opponent has a winning cell w:                  # no legal pass
        play w (the block)
        if opponent still has a winning cell: return -WIN   # two cells
        if forced_left ≤ 0: return -evaluate(child, opponent)  # heuristic
        return -_quiesce(child, -β, -α, opponent, qs_depth - 1, forced_left - 1)
    if board is full: return 0                         # draw

    (optional VCF probe, qs_vcf_depth > 0)
    stand_pat = evaluate_board(board, stone)
    if stand_pat ≥ β: return stand_pat     # Position already good enough
    α = max(α, stand_pat)

    if qs_depth ≤ 0: return stand_pat      # Maximum extension reached

    for each four-threat move:
        score = -_quiesce(child, -β, -α, opponent, qs_depth - 1, forced_left)
        update α

    return α
```

Immediate threats are resolved before stand-pat at every `qs_depth`, including
zero. A side facing an opponent winning cell has no legal pass, so stand-pat is
not a valid lower bound there: an own immediate win takes precedence; two
distinct opponent winning cells are a forced loss; a single one is answered by
searching the block alone, even at `qs_depth ≤ 0`. The block consumes
`qs_depth` like any other ply (it may go below zero; the child then still
resolves its own immediate threats before standing pat), so the attacker's
continuation after a forced block at the horizon is evaluated statically.
`_MAX_QS_FORCED_PLIES` bounds the blocks along one line (block-makes-four
chains); when it runs out the node returns a static evaluation — a
heuristic, never a terminal score (#135). Not consuming `qs_depth` for the
block was measured at +25 % think time (+49 % in the middle game) on the
bench set and rejected; this variant measured about +6–9 % (PR #155).

### Properties

| Property       | Value                                        |
| -------------- | -------------------------------------------- |
| Max extra depth| 4 plies (`_MAX_QS_DEPTH`); mandatory blocks are still searched below it, at most 8 per line (`_MAX_QS_FORCED_PLIES`) |
| Move types     | Four-threats only (attack + defence)         |
| Stand-pat      | Static eval as lower bound, only when no immediate defence is mandatory |
| Terminal scores| ±100 000 only for an immediate five, two opponent winning cells or a VCF proof |
| Purpose        | Avoid horizon effect for tactical sequences  |

This prevents the brain from blindly cutting off the search when an unresolved
four-in-a-row threat exists just beyond the horizon.

---

## Aspiration Windows

After the first iterative-deepening iteration, subsequent iterations search
with a narrow window `[prev_score - 50, prev_score + 50]` instead of
`[-∞, +∞]`.

| Outcome        | Action                                         |
| -------------- | ---------------------------------------------- |
| Score in window | Accept — search was efficient                  |
| Fail-low/high  | Re-search with full `[-∞, +∞]` window          |

The narrow window causes more cutoffs during the search.  The risk of
needing a re-search is low because scores rarely shift dramatically between
adjacent depths.

Aspiration windows are **skipped** when the previous score indicates a
near-terminal position (`|prev_score| ≥ 90,000`) to avoid misguided narrow
windows near wins/losses.

---

## Futility Pruning

At **depth 2** (one ply above leaf nodes), if the static evaluation of the
pre-move position plus a margin cannot reach alpha, non-first quiet moves
are skipped before they are played:

```
if depth == 2 and i > 0:
    if static_eval + margin ≤ α and not forcing(move):
        skip this move
```

A move is **forcing** when it makes an unbroken run of four or more (a
five included) or blocks one of the opponent's (`_is_four_threat_move`),
makes a four for the mover, straight or split (`XXX_X`, `XX_XX`), that
threatens five next move (`_makes_four_threat_move`, the detection VCF
and PNS use), or makes an exact three for the mover
(`_is_three_threat_move`: an unbroken run of three that one more stone can
turn into a live four, the threat solvers' default attack space).  A
double three is covered by the latter.  Such a
move can win outright, far beyond any margin, so it is always searched,
whether threat extensions and LMR are on or off.  (A split four of the
opponent threatens five at once, so its block is the urgent move, searched
first.)  Before #136 futility ran
before any classification, and a winning four or double three ordered
second was cut, leaving the node a false upper bound.  Split fours have been
exempt only since #158: the test uses the current alpha, which rises in the
move loop, so even with a wide window a winning double split four was cut
once an earlier move had lifted alpha.  The classification
is computed only for moves about to be cut, and the four-threat result is
reused for the extension and LMR decisions.

| Property  | Value                                              |
| --------- | -------------------------------------------------- |
| Depth     | Applied at depth 2 only                            |
| Margin    | `futility_margin` 1,500; `early_game_futility_margin` 800 |
| Exceptions | The first move, and every forcing move             |
| Risk      | Quiet moves with huge swings can still be missed    |

Futility stays a selective heuristic: quiet moves are cut on a static
bound, not a proof.  The margin of 1,500 is conservative — it roughly
covers a live-three plus a fork bonus.  Not exempt: blocking an opponent's
three, and split threes (outside the default attack space).  LMR and
quiescence move generation retain the unbroken-four rule (#168).
Quiescence also probes the mover's VCF, including split fours.

At depth 2 or greater, an extension keeps the current depth for one
child and consumes one remaining extension. It applies to unbroken fours
made or blocked and to the mover's own split fours (#234). Shallow
ordering already identifies these moves. Other nodes check the move
before placing the stone. The extra eligibility does not exempt a move
from LMR. After `H8 G7 I9 H6 F8 I5 I8 J4 K3 G8 G9 G6 I7`, White's G4
forces G5 just as G5 forces G4. Both leave Black a winning attack.
Extending only G5 hid the loss after G4 at Hard depth 4.

Futility runs after the branching cap. At shallow nodes the cap keeps
the mover's fours (see
Move Ordering), but an exact three ranked past it is never reached.

---

## Evaluation Cache

A dict-based cache `zobrist_hash → score` avoids redundant calls to
`evaluate_board()`.  The cache is shared across all iterative deepening
iterations and used in:

1. **Quiescence search** — standing-pat evaluation.
2. **Futility pruning** — lazy static eval computation.

### Perspective correctness

The eval cache stores scores keyed by Zobrist hash, which encodes the
side-to-move.  This means `evaluate_board(board, BLACK)` and
`evaluate_board(board, WHITE)` produce different hashes and are stored
separately.

> **Note:** The eval cache is intentionally **not** used in `_order_moves()`
> to avoid a perspective mismatch: ordering evaluates positions from the
> current player's view but hashes there encode the *opponent's* turn (after
> an incremental update).  Using the cache in ordering would store
> current-player scores under opponent-to-move keys, poisoning later lookups
> in quiescence and futility pruning.

---

## Parameters

### Constructor / CLI parameters

| Parameter | Default | Range | Controls | Effect of increasing |
| --------- | ------- | ----- | -------- | -------------------- |
| `depth` | 4 | 1–10 | Maximum search depth (plies) | Stronger but exponentially slower |
| `vcf_depth` | 0 | 0–40 | Root-level VCF pre-check depth | Detects forced wins before main search |
| `selective_pns_nodes` | 0 | 0–1,000,000 | Root PNS after VCF checks (requires `vcf_depth > 0`) | 200,000 for the depth-4 profile, 0 disables |
| `vcf_breaker_pns_nodes` | 0 | 0–1,000,000 | When the opponent has a VCF: PNS budget per breaker for checking it leaves no other forced win (0: pick the best-evaluated breaker) | Fewer breakers that still lose to three-threats; `gomoku.toml` uses 10,000 (+56 Elo) |
| `vcf_breaker_time_s` | 2.0 | 0.1–60 | Shared budget for root VCF breaker probes (seconds) | Probes more breakers |
| `probe_threads` | 1 | 1–64 | Threads probing breakers in parallel; the breaker picked is the one a single thread would pick from the same results | More breakers probed in time, on a free-threaded Python (`python3.14t`) only |
| `qs_vcf_depth` | 0 | 0–40 | VCF depth inside quiescence search | Adds tactical vision at leaf nodes |
| `threat_ordering` | true | — | Promote threat moves in move ordering | Better ordering, more cutoffs |
| `threat_extensions` | 0 | 0–8 | Extra plies for forcing moves | Deeper search on tactical lines |
| `null_move_pruning` | false | — | Enable null-move (pass-a-turn) pruning | Reduces branching on non-PV nodes |
| `null_move_reduction` | 2 | 1–4 | Reduction R for null-move search | Higher R = faster but riskier |
| `lmr` | false | — | Enable Late Move Reduction | Later moves searched at reduced depth |
| `lmr_threshold` | 3 | 2–10 | Move index where LMR starts | Lower = more aggressive pruning |
| `lmr_min_depth` | 3 | 2–10 | Minimum depth to apply LMR | Lower = LMR at shallower nodes too |
| `time_limit_s` | 0.0 | 0–600 | Cooperative deadline for the whole AlphaBeta decision in seconds | 0 disables this deadline before API clamping |
| `opening_book` | `""` | — | Path to opening book JSON file | Valid file hits yield to immediate wins and unique forced blocks |

### Early-game parameters

When the board has few stones (≤ `early_game_threshold` occupied cells), the
brain uses tighter settings to save time in sparse positions where distant
cells add little value.

| Parameter | Default | Range | Controls |
| --------- | ------- | ----- | -------- |
| `early_game_radius` | 1 | 1–2 | Candidate generation radius in the opening |
| `early_game_threshold` | 6 | 2–15 | Max occupied cells for reduced-radius mode |
| `early_game_max_candidates` | 10 | 5–20 | Max candidates per node in early game |
| `early_game_lmr_threshold` | 2 | 1–10 | LMR kick-in index during early game |
| `early_game_futility_margin` | 800 | 200–1500 | Futility margin in early game (tighter) |

### Internal constants

| Constant            | Value  | Purpose                                     |
| ------------------- | ------ | ------------------------------------------- |
| `_KILLER_SLOTS`     | 2      | Killer moves per depth level                |
| `_MAX_CANDIDATES`   | 20     | Branching factor cap (mid/late game)        |
| `_MAX_QS_DEPTH`     | 4      | Extra plies in quiescence                   |
| `_MAX_QS_FORCED_PLIES` | 8  | Mandatory blocks per quiescence line (`alphabeta_quiescence.py`) |
| `_ASPIRATION_WINDOW`| 50     | Half-width of aspiration window             |
| `_FUTILITY_MARGIN`  | 1,500  | Futility pruning threshold (mid/late game)  |

### Tuning guidelines

Keep `probe_threads = 1` for AlphaBeta, especially with concurrent games.
[Screening on 48 fixtures](https://github.com/dominik-skorka/gomoku/issues/189#issuecomment-7654012901)
found a 12.05% reduction in total time with four threads on 3.14t
and a 4.61% increase with the GIL enabled. In the
[paired match](https://github.com/dominik-skorka/gomoku/actions/runs/49121633225)
under the [same conditions as Threat](THREAT_BRAIN.md#choosing-a-probe-thread-count),
four threads reduced mean move time by only 2.59% (882.55 to 859.71 ms).
Median time was 20.32 vs 20.53 ms and p95 was 2390.92 vs 2333.45 ms.
All 150 colour-swapped pairs had identical moves within each pair.
Four threads scored 149 wins, 2 draws and 149 losses, giving 0 Elo
(95% paired CI −6.40 to +6.40). Both sides made the same tuning error
in review. The small mean saving does not justify using extra cores by default.

| Scenario                  | Recommendation                                    |
| ------------------------- | ------------------------------------------------- |
| Fast play / low resources | `depth=2` — uses quiescence for tactical safety   |
| Default / balanced        | `depth=4, vcf_depth=20, threat_ordering=true`     |
| Tactical strength         | `depth=4, vcf_depth=20, qs_vcf_depth=12, threat_extensions=2` |
| Maximum strength          | `depth=6, vcf_depth=20, qs_vcf_depth=6, lmr=true, null_move_pruning=true, time_limit_s=120` |
| Timed tournament          | Allow for cooperative overruns. Enforce strict deadlines externally (see [Move timing](#move-timing)). |

> **Note:** Each additional depth level roughly multiplies search time by the
> effective branching factor (~8–15 with pruning).  The improvements (TT,
> move ordering, PVS, futility, LMR, null-move) keep this manageable up to
> depth 5-6.  `threat_extensions` adds depth only on forcing lines, so its
> cost is bounded.

---

### File opening book

A coordinate outside the board or a move that maps to an occupied cell
counts as a miss. AlphaBeta continues with the built-in book and normal
search. Only a valid file hit triggers an extra tactical check. An immediate
win takes priority, followed by a block if the opponent has exactly one
winning cell. With several opponent winning cells, no single block suffices,
so the book move stands. Diagnostics record `instant_win`, `instant_block`
or `opening_book` according to the move source.

## Example Scenarios

### Example 1 — TT-seeded move ordering avoids tactical blunder

```
Iterative deepening d=1..4:

d=1:  best_move = (7,7),  score = +120    TT entry stored
d=2:  TT suggests (7,7) first → searched first → confirms
d=3:  TT suggests (7,7) first → deeper search finds (7,8) better
d=4:  TT suggests (7,8) first → all other moves pruned quickly
      → 73% of nodes pruned compared to plain alpha-beta
```

### Example 2 — Quiescence prevents horizon effect

```
Board (Black to move, depth=4 search ends here):

  Row 7:  . . X X X O .     Black has 3-in-a-row

Plain alpha-beta at depth 0:
  → static eval = +800 (looks good for Black)

With quiescence:
  → extends: White blocks at (7,5) → +200
  → or: Black plays (7,5) → five → +100,000
  → correct evaluation reveals the tactical opportunity
```

### Example 3 — Aspiration window saves time

```
d=3 score: +150

d=4 aspiration window: [100, 200]
  → Search returns +170 (within window) ✓
  → Saved ~40% of nodes vs. full-width search

d=4 aspiration window: [100, 200]
  → Search returns +80 (fail-low)
  → Re-search with [-∞, +∞] → true score is +80
  → Small cost for the re-search, but rare
```

### Example 4 — PVS scout confirms best move cheaply

```
Move ordering after TT + killers:
  Move 1: (7,8)  → full window search → score = +250
  Move 2: (6,7)  → scout [-251, -250] → returns -280 → ≤ α ✓ (pruned)
  Move 3: (8,8)  → scout [-251, -250] → returns -190 → > α → re-search!
                  → full window → score = +190 → doesn't beat +250
  Move 4-20: scouts all confirm ≤ α quickly

  Total: 1 full search + 1 re-search + 18 cheap scouts
```

### Example 5 — Futility pruning skips hopeless moves

```
Depth 2, α = +300, static eval = -1500

eval + FUTILITY_MARGIN = -1500 + 1500 = 0 < 300 (= α)

  Move 1: (4,4) → searched fully (i=0, always searched)
  Move 2-20: quiet ones skipped — position is too far behind;
             fours (straight or split) and exact threes still searched
```

---

## Configuration & Usage

### Python API

```python
from gomoku_brain.alphabeta import AlphaBetaBrain

# Basic usage
brain = AlphaBetaBrain(depth=4)
move = brain.get_move(board, stone)

# Full construction with all enhancements
brain = AlphaBetaBrain(
    depth=6,
    vcf_depth=20,
    qs_vcf_depth=12,
    threat_ordering=True,
    threat_extensions=2,
    null_move_pruning=True,
    null_move_reduction=2,
    lmr=True,
    lmr_threshold=3,
    lmr_min_depth=3,
    time_limit_s=120.0,
    opening_book="opening_book.json",
)
```

### CLI

```bash
# Default settings
uv run gomoku play --black alphabeta --white threat

# With a file-based opening book
uv run gomoku play --black alphabeta --white threat --opening-book books/15x15.json
```

### gomoku.toml

Aliases are independent. Both shipped AlphaBeta profiles use the
`pattern_open3` evaluator for the main search and probe multiple VCF
breakers with PNS. Root VCF can return before iterative deepening, so
increasing depth alone cannot catch a follow-up threat on that path.
Probing costs extra time when there are several defences. Each breaker
gets up to 10,000 nodes, with a shared two-second probe budget. A PNS
disproof applies only to the searched threat space.

Selected settings from the two profiles:

```toml
[brains.alphabeta]
type = "alphabeta"
depth = 4
vcf_depth = 20
vcf_breaker_pns_nodes = 10_000
vcf_breaker_time_s = 2.0
probe_threads = 1
evaluator = "pattern_open3"
qs_vcf_depth = 12
threat_ordering = true
threat_extensions = 2
null_move_pruning = true
null_move_reduction = 2
lmr = true
lmr_threshold = 3
lmr_min_depth = 3
time_limit_s = 120.0

# Deeper variant as a named alias
[brains.alphabeta_depth_6]
type = "alphabeta"
depth = 6
vcf_depth = 20
vcf_breaker_pns_nodes = 10_000
vcf_breaker_time_s = 2.0
probe_threads = 1
evaluator = "pattern_open3"
qs_vcf_depth = 6
threat_ordering = true
threat_extensions = 2
null_move_pruning = true
lmr = true
lmr_threshold = 2
lmr_min_depth = 2
time_limit_s = 120.0
```

---

## Brain Comparison

| Aspect              | Alpha-Beta             | Threat                       |
| ------------------- | ---------------------- | ---------------------------- |
| Search type         | General (all moves)    | Threat-focused (forcing only)|
| Depth               | 4 plies typical        | 20 plies (VCF), 12 (VCT)    |
| Branching factor    | ~8-15 (after pruning)  | ~2-5 (threats only)          |
| Strength: opening   | Good                   | Falls back to alpha-beta     |
| Strength: midgame   | Good                   | Good (threat sequences)      |
| Strength: endgame   | May miss forced wins   | Excellent (deep VCF/VCT)    |
| Key advantage       | Positional awareness   | Tactical depth               |
| Key weakness        | Limited depth           | Blind to non-forcing moves   |
| Used by threat brain| —                      | As Phase 4 fallback          |
