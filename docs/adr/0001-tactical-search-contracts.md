# ADR 0001: Tactical search contracts

| Field | Value |
|---|---|
| Status | Accepted: Dominik accepts it by accepting the pull request that adds this file (#166) |
| Date | 2026-12-09 |
| Decision owner | Dominik |
| Parent initiative | #133 |
| Supersedes | The ADR draft in the original #142 (preserved in its comments) |

## Context

The engine has several brains (alpha-beta, threat, MCTS and simpler ones)
behind the `Player`, `Evaluator` and `MoveGenerator` interfaces.  Two kinds
of tactical code live side by side:

- **Exact detectors** answer a question about one position: is there an
  immediate five, which cells complete a four (straight or split), which
  cells defend a three.  Examples: `_find_four_threats` /
  `find_four_threats_grid`, `makes_four_threat`, `_find_three_threats`,
  `_find_winning_move` (`docs/THREATS.md`).
- **Selective policies** decide what a search looks at: alpha-beta's
  futility pruning, branching cap, move ordering, threat extensions, LMR
  and quiescence; the threat solvers' `ThreatSpace` (which threats the
  attacker plays and which replies the defender gets).

Fixes in #135–#165 showed the same failure pattern several times: a
selective policy silently overrode an exact fact (a forcing move pruned,
a four cut, a backend answering differently), and a bounded negative result
was read as safety.  Experiments (#70, #71, #78, and the quiescence
split-four measurement recorded in `evaluate_jit.is_four_threat`) also
showed that wider search has a real cost and does not by itself make play
stronger.  The rules below were followed implicitly; this record makes
them explicit so that later changes can be checked against them.

## Alternatives

| Alternative | Benefit | Cost / why not chosen |
|---|---|---|
| Keep every detector and verdict independent, no written contract | No work | Contracts drift; the same class of bug returns (#136, #158, #160, #142) |
| One full move profile (all threats of both sides) per candidate | One semantic interface | Heavy allocation and scanning in the hot path; not justified by any benchmark |
| Full-width or quiet-move search everywhere (sound everywhere) | More complete | #70: +27 % think time for +5 Elo (interval −22 to +31); #78: strict checking 24–314 s per sampled decision |
| **Exact primitives plus per-consumer selective policies, with the boundary written down** | Correctness boundary is clear, selectivity is kept | Needs parity tests and measurement per policy change; chosen |

## Decision

### 1. Exact facts take precedence over selective policies

A selective policy may skip quiet moves; it may not remove a move that an
exact fact makes mandatory or decisive:

- An immediate win is played and an immediate opponent win is blocked
  before any ordering, cap or pruning (`AlphaBetaBrain._find_urgent_move`;
  quiescence resolves immediate threats before stand-pat, #135).
- Forcing moves are never cut by futility pruning: a four (straight or
  split) or the block of an unbroken four, and an exact three
  (`_is_four_threat_move`, `_makes_four_threat_move`,
  `_is_three_threat_move`; #136, #158).
- At shallow nodes (`depth < eval_ordering_depth`) the branching cap
  never cuts the mover's fours (`_own_four_moves`; #160), except at
  urgent-block nodes, where every move but the block loses anyway.

Each consumer's current policy, which is a choice, not a fact:

| Consumer | Classification | Class default (`gomoku.toml` `[brains.alphabeta]`) | Source |
|---|---|---|---|
| Futility (depth 2) | Fours (split included), blocks of unbroken fours, exact threes are exempt | on; margin 1,500, 800 early (same) | #136, #158 |
| Branching cap, shallow nodes | The mover's fours, split included, are kept past the cap | cap 20, 10 early (same) | #160 |
| Branching cap, deep nodes | Evaluation order; fours can be cut | same cap | measured, no change (#164) |
| Threat extensions | Extend unbroken fours made or blocked, plus the mover's own split fours, while depth ≥ 2 and budget remains. Each extension consumes one unit. | `threat_extensions` 0 (2) | #234 |
| Threat-ordering tier, LMR | Unbroken runs of four or more, made or blocked (`is_four_threat`); the same rule on the JIT and Python backends.  The ordering tier also promotes double open-three forks for either side (`_split_threats`, `include_forks=True`) | tier on (on); `lmr` off (on) | #142; split fours measured, no change (#168): no net tactical gain in a 6-game review (indicative); in extensions and LMR +24 % main-search nodes and +19 % think time |
| Quiescence | Unbroken fours for both sides; split fours left out on purpose (nearly tripled QS nodes without a measured gain) | `qs_vcf_depth` 0 (12) | `evaluate_jit.is_four_threat`, `docs/THREATS.md` |
| Threat solvers (VCF, VCT, PNS) | `ThreatSpace`: straight and split fours; threes per configuration; exact three defences (#137) | `gomoku.toml` | `threat_space.py`, `packages/gomoku-brain/docs/THREAT_BRAIN.md` |

A change to any row is a policy change: it is measured (nodes, bench,
tactical regressions; a strength match when strength is claimed) and
decided per consumer.  It does not change the exact detectors.

### 2. Proof scope

| Result | Meaning | May be used as |
|---|---|---|
| `PROVED` (PNS), a VCF/VCT move, `Verdict.LOST` | The attacker has a forced win, **if** the defender model is sound for that `ThreatSpace` (it is for the measured default; #63 fuzzes PNS proofs against an exhaustive oracle) | A win certificate under that model |
| `DISPROVED` (PNS), VCF/VCT `None`, `Verdict.SAFE` | No forced win **within the searched threat space and depth** | A scoped negative: a reason to prefer a move, not a guarantee that it is safe |
| `UNKNOWN` (PNS), `Verdict.UNPROVEN` | The node or time budget ran out, or the search was stopped | Nothing: neither proof nor disproof |

- A scoped negative is not game-theoretic safety.  The threat space leaves
  out quiet moves, so a defence that passes the probe can still lose to a
  quiet reply.  #78 records such a game: 8 breakers were `DISPROVED` and
  only one really held; checking every White reply with a large PNS
  budget found quiet winning replies against the other seven.
- A timeout or a stop yields `UNKNOWN` and must never be turned into a
  negative.  `pns_threat_status` returns `UNKNOWN` on budget (#37) or
  stop (#59), the breaker probes map it to `Verdict.UNPROVEN`, and the
  probe loops prefer a `SAFE` candidate to an `UNPROVEN` one.  Alpha-beta
  abandons an iteration that hits `time_limit_s` (`_SearchTimeout`)
  without storing its unfinished node.
- At adoption, one consumer deviated.  `pns_threat_search` folds `UNKNOWN`
  into `None`, and the threat brain's step 6 (`_check_opponent_vct`) used
  it. An opponent PNS search that exhausted `pns_nodes` or `pns_time_s`
  was treated like "no forced win", and the brain continued to the fork
  block and the alpha-beta fallback.  (Step 4 used the same wrapper for
  its own win, where `None` only means "no win found" and is not used as
  safety.)  #138 requires every caller to keep the three results apart.
- Heuristic scores are never proofs.  Quiescence returns ±100,000 only
  for an immediate five, two opponent winning cells or a VCF proof
  (`ALPHABETA_BRAIN.md`, Quiescence).  A capped or pruned search is a
  bound, not a value.
- The names `Verdict.SAFE` and `DISPROVED` stay for compatibility.  Their
  docstrings state the scope.  Whether `SAFE` is renamed is left to #138.

**Implementation update (2026-12-13, #138).** Threat now preserves
the PNS status at both root calls. The move-only wrapper remains
available for compatibility. Both brains prefer the first scoped
negative in evaluation order over an unresolved probe. The internal
name `Verdict.NO_WIN_IN_SCOPE` aliases `Verdict.SAFE` to preserve its
name and value. `ProbeResult.safe` remains a compatibility accessor.
The opening filter retains unresolved positions unless at least one
side proves a win. This preserves the historical sampling policy.
The small exhaustive counterexample in `test_pns.py` illustrates why
a scoped negative cannot certify safety.

### 3. Cache validity

A cached search result is valid only for the context it was computed in:
position, side, attacker, threat space and depth.  Within that context:

- the VCF/VCT caches (`_ThreatCache`, keyed by `(zobrist, attacker, space)`) reuse
  a proof at the same or greater remaining depth and a disproof only at the
  same or smaller depth;
- the alpha-beta transposition table reuses bounds and exact scores at the
  same or greater depth, and its best move as an ordering hint at any depth;
- the tactical caches (VCF/VCT, PNS, transposition table, evaluation and
  quiescence caches) live for one decision; longer lifetimes need a new
  decision.  The MCTS tree, kept across moves with `reuse_tree`, is the
  existing exception and is not a tactical cache.

The threat space is part of the VCF/VCT cache key (#167), so one cache may
serve several spaces and a result from one space is never reused in
another.  Before #167 this held only by convention: every `own_space`
query had our stone as attacker, every `opponent_space` query the
opponent.

**Implementation note (2026-12-13, #139).** Alpha-beta requires identical
remaining threat extensions in addition to sufficient stored depth for
both scores and bounds. A different allowance permits only a move hint.
The allowance travels with the record through generation promotion.
Keeping one record per position preserves depth-preferred replacement
and the per-decision capacity. Equal total depth plus allowance does not
imply equivalent selective searches.

### 4. Budget ownership

One decision owns one time budget; a sub-search takes a slice of it and
cannot reset it.  Unfinished work is `UNKNOWN` (section 2).

Implemented in #140. The move's `time_limit_s` bounds all stages.
Local limits such as `vcf_breaker_time_s`, `pns_time_s` and the
fallback's `time_limit_s` can only shorten the inherited deadline.

For #210 the tactical child ends at 90% of a finite move budget.
Fallback can start earlier and inherits the original parent. Expiry
never grants fresh time. A completed block or verified breaker takes
priority over unrestricted search. Interrupted ranking uses the best
fully scored eligible move, or the first eligible move if none was
scored. The score does not prove safety.

### 5. Implementation style

- Prefer the existing JIT kernels and their pure-Python fallbacks, which
  give the same answer (parity is tested), to a new object per candidate.
- Test oracles stay independent of production move generation, win
  detection and search (`packages/gomoku-brain/tests/search_oracle.py`).
- Keep deliberate selective filtering, such as quiescence without split
  fours, unless a measurement supports changing it.

## Consequences

- New tactical changes are reviewed against this record.  A claimed proof
  must be sound under section 2.  A pruning or ordering change must respect
  section 1, and its table row is updated in the same PR.
- Documentation states the scope of negative results
  (`packages/gomoku-brain/docs/THREAT_BRAIN.md`, the `Verdict` and probe
  docstrings).
- Open follow-ups: #139 (transposition-table reuse with threat extensions), #140 (shared
  budget), #141 (constrained defensive search).  #167 (cache scoping) is
  done; #168 (split fours per consumer) was measured and changed nothing.
- Revisit this decision if profiling shows duplicated detection to be a
  material bottleneck, or if a stronger architecture (an incremental
  threat board, DFPN) is demonstrated.

## Validation

- An independent exhaustive oracle checks claimed wins and short-horizon
  scores (`search_oracle.py`, `test_pns_fuzz.py`, the futility and cap
  oracle corpora in `test_alphabeta_search.py`).
- Each fix comes with a deterministic regression test that fails before it
  and passes after it, with JIT on and off.
- JIT/Python parity tests cover the shared classifiers.
- Performance is checked with fixed bench positions
  (`gomoku bench`; #133 guardrail: at most +10 % median and +20 % p95 per
  move), and strength with paired-opening matches when strength is
  claimed.
- Fresh CI runs on the pull request and again after merge.
