"""Opt-in defence experiment (#141). All comparisons use ordered, serial PNS."""

from collections.abc import Callable

from gomoku.diagnostics import current_move_diagnostics
from gomoku.models import Move, Stone
from gomoku.settings import DefencePolicy

from gomoku_brain.alphabeta_ordering import _scored_moves
from gomoku_brain.pns import PNSStatus, pns_threat_status
from gomoku_brain.search_budget import SearchBudget, SearchTimeout
from gomoku_brain.search_state import SearchState
from gomoku_brain.threat_space import DEFAULT_THREAT_SPACE, ThreatSpace

type RankDefences = Callable[[list[Move], SearchBudget], Move]


def compare_breakers(
    state: SearchState,
    stone: Stone,
    durable: list[Move],
    breakers: list[Move],
    budget: SearchBudget,
    policy: DefencePolicy,
    rank: RankDefences,
    *,
    nodes: int,
    space: ThreatSpace = DEFAULT_THREAT_SPACE,
    vcf_depth: int = 20,
    counterattacks: bool = False,
) -> Move:
    """Rank ALL breakers, preferring durable ones. Only a scoped proof removes a move."""
    diag = current_move_diagnostics()
    try:
        scored = _scored_moves(state, breakers, stone, budget)
    except SearchTimeout:
        return (durable or breakers)[0]
    preferred = set(durable)
    ordered = sorted((m for _, m in scored), key=lambda m: m not in preferred)
    if diag is not None:
        diag.notes.append(f"Defence {policy}: {', '.join(map(str, ordered))}")

    def probe(move: Move, limit: int, stage: SearchBudget) -> PNSStatus:
        if not limit or stage.expired():
            return PNSStatus.UNKNOWN
        state.make(move.row, move.col, stone)
        try:
            status, _ = pns_threat_status(
                state,
                stone.opponent(),
                max_nodes=limit,
                max_time_s=stage.remaining(),
                budget=stage,
                space=space,
                vcf_depth=vcf_depth,
                check_root_counterattacks=counterattacks,
            )
        finally:
            state.unmake()
        if diag is not None:
            diag.notes.append(f"Defence {move} ({limit} nodes): {status.name}")
        return status

    # Reserve part of the stage for the second pass. Unvisited moves remain eligible.
    first = budget if policy == "fixed" else budget.child(0.6 * budget.remaining())
    limit = 30_000 if policy == "fixed" else min(nodes, 10_000)
    unknown = []
    for move in ordered:
        status = probe(move, limit, first)
        if status is PNSStatus.DISPROVED:
            return move
        if status is PNSStatus.UNKNOWN:
            unknown.append(move)
    if not unknown:
        return ordered[0]
    if policy == "adaptive" and nodes and len(unknown) > 1 and probe(unknown[0], 30_000, budget) is PNSStatus.PROVED:
        return unknown[1]
    if policy == "constrained" and len(unknown) > 1 and not budget.expired():
        return rank(unknown, budget)
    return unknown[0]
