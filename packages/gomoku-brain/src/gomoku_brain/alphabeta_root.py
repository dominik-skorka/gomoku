"""Root-level VCF pre-check for ``AlphaBetaBrain``.

Before spinning up the main alpha-beta search, the brain runs a quick
VCF probe from the root:

* If we have a forced VCF win, return it immediately — no main search
  needed.
* If the *opponent* has a forced VCF win, restrict the root candidate
  set to moves that genuinely break the threat (durable breakers) and
  pick the positionally best one — or, with a breaker probe budget, the
  best one after which the opponent has no other forced win in its
  threat space (a scoped negative, not a safety proof).
* Otherwise, return ``None`` and let the caller run normal search.

This logic is significant enough (≈90 lines) that bundling it into the
massive ``AlphaBetaBrain.get_move`` would obscure both halves.  Pulling
it into its own module also lets the diagnostics and decision-path
tags travel with the function rather than being woven through the
search code.
"""

import threading

import logfire
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.settings import DefencePolicy

from gomoku_brain.alphabeta_ordering import _scored_moves
from gomoku_brain.candidates import get_candidate_moves
from gomoku_brain.defence import RankDefences, compare_breakers
from gomoku_brain.search_budget import UNLIMITED, SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_detect import _find_winning_move
from gomoku_brain.threat_search import BreakerTimeout, _vcf, classify_vcf_breakers


def selective_pns(board: Board, stone: Stone, nodes: int, budget: SearchBudget) -> Move | None:
    """Check competing live-three attacks when counter-fours can hide a win.

    Called only after both root VCF checks. Count distinct attack cells:
    a double three at a single cell is just one candidate. A failed or
    incomplete proof leaves ordinary alpha-beta selection unchanged.
    """
    from gomoku_brain.pns import PNSStatus, pns_threat_status
    from gomoku_brain.threat_detect import _find_three_threats, _has_any_four_threat, _scan_context

    ctx = _scan_context(board)
    if not _has_any_four_threat(board, stone.opponent(), ctx):
        return None
    attacks = {(m.row, m.col) for m, _ in _find_three_threats(board, stone, ctx)}
    if len(attacks) < 2:
        return None

    # Reserve half the remaining search time for ordinary search if
    # the proof is inconclusive. The solver also checks inside expansions.
    limit = min(5.0, budget.remaining() / 2)
    if limit <= 0:
        return None
    status, move = pns_threat_status(board, stone, max_nodes=nodes, max_time_s=limit, budget=budget.child(limit))
    return move if status is PNSStatus.PROVED else None


def root_vcf(
    board: Board,
    stone: Stone,
    vcf_depth: int,
    breaker_pns_nodes: int = 0,
    breaker_pns_time_s: float = 2.0,
    breaker_threads: int = 1,
    budget: SearchBudget = UNLIMITED,
    *,
    policy: DefencePolicy = "baseline",
    rank: RankDefences | None = None,
) -> Move | None:
    """Run VCF at the root for *stone* and its opponent.

    Returns:

    * The instant winning move if *stone* has one (five-in-a-row).
    * The first attack of *stone*'s forced VCF, if one exists.
    * The positionally best **durable breaker** of the opponent's VCF
      when the opponent has a forced win.  When no breaker exists, the
      opponent's instant-win cell is returned (so we at least block the
      five-in-a-row).
    * ``None`` when neither side has a VCF — the caller should run its
      normal search.

    The function emits the same ``decision_path`` / ``notes`` / threat
    annotations on the active diagnostics record as the original
    method did, so post-game analysis sees no behavioural change.
    """
    from gomoku.diagnostics import current_move_diagnostics

    diag = current_move_diagnostics()

    # 0) Instant win — check before the expensive VCF search.
    instant = _find_winning_move(board, stone)
    if instant is not None:
        logfire.info("AlphaBeta instant win: {move}", move=str(instant))
        if diag is not None:
            diag.decision_path = "instant_win"
        return instant

    # 1) Do we have a forced win?
    our_vcf = _vcf(board, stone, vcf_depth, budget=budget)
    if our_vcf is not None:
        logfire.info("AlphaBeta VCF win: {move}", move=str(our_vcf))
        if diag is not None:
            diag.decision_path = "vcf_win"
            diag.our_threats = diag.our_threats.model_copy(update={"vcf_result": "win"})
        return our_vcf

    # 2) Does the opponent have a forced win we must disrupt?
    opp = stone.opponent()
    opp_vcf = _vcf(board, opp, vcf_depth, budget=budget)
    if opp_vcf is None:
        if diag is not None:
            diag.notes.append("No VCF for either side")
        return None  # No VCF concern — proceed with normal search.

    logfire.info("Opponent has VCF starting at {move}, searching breakers", move=str(opp_vcf))
    if diag is not None:
        diag.opp_threats = diag.opp_threats.model_copy(update={"vcf_result": "win"})
        diag.notes.append(f"Opponent VCF at {opp_vcf}, searching breakers")

    candidates = get_candidate_moves(board, radius=2)
    try:
        durable, breakers = classify_vcf_breakers(board, candidates, stone, vcf_depth, budget=budget)
    except BreakerTimeout as exc:
        if exc.defence is not None:
            if diag is not None:
                diag.decision_path = "vcf_breaker"
                diag.notes.append("Deadline during classification; using a confirmed VCF breaker")
            return exc.defence
        if diag is not None:
            diag.decision_path = "vcf_precheck"
            diag.notes.append("Deadline during breaker classification; blocking the known threat")
        return _find_winning_move(board, opp) or opp_vcf

    if not breakers:
        # Nothing breaks the VCF — position is lost.  Prefer blocking an
        # instant winning move (five-in-a-row) over the multi-step VCF
        # start, since the instant win ends the game immediately.
        block = _find_winning_move(board, opp)
        if block is None:
            block = opp_vcf
        logfire.info(
            "No VCF breaker found, blocking opponent VCF start: {move}",
            move=str(block),
        )
        if diag is not None:
            diag.decision_path = "vcf_block_no_breaker"
            diag.chosen_move = block
            diag.notes.append(f"No VCF breaker, blocking opponent at {block}")
        return block

    if policy != "baseline" and rank is not None and len(breakers) > 1:
        if diag is not None:
            diag.decision_path = "vcf_breaker"
        return compare_breakers(
            SearchState.from_board(board, stone),
            stone,
            durable,
            breakers,
            budget.child(breaker_pns_time_s),
            policy,
            rank,
            nodes=breaker_pns_nodes,
        )

    effective = durable if durable else breakers
    logfire.info(
        "VCF breakers: {total} total, {durable} durable, using {n}",
        total=len(breakers),
        durable=len(durable),
        n=len(effective),
    )
    if diag is not None:
        diag.decision_path = "vcf_breaker"
        diag.notes.append(f"VCF breakers: {len(breakers)} total, {len(durable)} durable, using {len(effective)}")

    if len(effective) == 1:
        logfire.info("Single VCF breaker: {move}", move=str(effective[0]))
        return effective[0]

    # Multiple breakers — pick via evaluation (make/unmake on one state
    # instead of a Pydantic board copy per breaker).
    state = SearchState.from_board(board, stone)
    try:
        scored = _scored_moves(state, effective, stone, budget)
    except SearchTimeout:
        return effective[0]
    if breaker_pns_nodes > 0:
        probed = _probe_breakers(state, stone, scored, breaker_pns_nodes, breaker_pns_time_s, breaker_threads, budget)
        if probed is not None:
            return probed
    return scored[0][1]


def _probe_breakers(
    state: SearchState,
    stone: Stone,
    scored: list[tuple[float, Move]],
    pns_nodes: int,
    time_s: float,
    threads: int = 1,
    budget: SearchBudget = UNLIMITED,
) -> Move | None:
    """Breaking the VCF is not enough if the opponent keeps a forced win
    that also uses threes.  Probe the breakers, best evaluation first,
    with a threat-space PNS for the opponent: return the first after which
    it is ``DISPROVED``, else the best whose probe ran out of budget
    (``UNKNOWN``), else ``None`` (every probe proved a win: keep the
    evaluation's pick).  The whole loop is capped at *time_s*; *threads*
    probes breakers in parallel (see :mod:`gomoku_brain.probe`).

    The same check the threat brain makes in ``ThreatBrain._probe_breakers``.
    """
    from gomoku_brain.pns import pns_threat_status
    from gomoku_brain.probe import Verdict, probe_in_order

    opp = stone.opponent()
    stage = budget.child(time_s)
    if stage.expired():
        return None

    def probe(after: SearchState, stop: threading.Event | None) -> Verdict:
        remaining = stage.remaining()
        if not remaining:
            return Verdict.UNPROVEN
        status, _ = pns_threat_status(after, opp, max_nodes=pns_nodes, max_time_s=remaining, stop=stop, budget=stage)
        return Verdict.from_pns(status)

    result = probe_in_order(state, stone, scored, probe, stage, threads)
    if result.no_win_in_scope is not None:
        logfire.info(
            "VCF breaker {move} leaves no win in the searched PNS threat space", move=str(result.no_win_in_scope)
        )
        return result.no_win_in_scope
    return result.unproven
