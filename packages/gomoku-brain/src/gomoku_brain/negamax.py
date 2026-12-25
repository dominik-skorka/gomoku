"""Negamax brain — negamax simplification of minimax."""

import time
from typing import Any, override

from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku.rules import check_winner
from gomoku.settings import NegamaxBrainSettings
from gomoku.strategies import get_evaluator, get_move_generator

from gomoku_brain.base import Brain
from gomoku_brain.brain_base import BrainSession
from gomoku_brain.candidates import _RADIUS
from gomoku_brain.search_budget import SearchBudget, deepen


class NegamaxBrain(Brain[NegamaxBrainSettings], name="negamax"):
    """Player using negamax search."""

    def __init__(self, settings: NegamaxBrainSettings | None = None, /, **overrides: Any) -> None:
        super().__init__(settings, **overrides)
        # Resolved once: the search calls them at every node.
        self._evaluate = get_evaluator(self.settings.evaluator)
        self._candidates = get_move_generator(self.settings.move_generator, _RADIUS)

    @override
    def choose_move(self, board: Board, stone: Stone, session: BrainSession) -> Move:
        budget = SearchBudget.start(self.settings.time_limit_s, time.monotonic)
        _, best_move = deepen(lambda depth, b: self._negamax(board, depth, stone, b), self.settings.depth, budget)
        assert best_move is not None
        return best_move

    def _negamax(
        self,
        board: Board,
        depth: int,
        stone: Stone,
        budget: SearchBudget,
    ) -> tuple[float, Move | None]:
        budget.checkpoint()
        candidates = self._candidates(board, stone)
        if not candidates:
            return 0.0, None

        best_score = float("-inf")
        best_move: Move | None = None

        for move in candidates:
            new_board = board.place_stone(move, stone)

            result = check_winner(new_board, move)
            if result is not None:
                if result.winner is stone:
                    return 100_000.0 + depth, move
                return -(100_000.0 + depth), move

            if depth <= 1:
                score = self._evaluate(new_board, stone)
            else:
                opp_score, _ = self._negamax(new_board, depth - 1, stone.opponent(), budget)
                score = -opp_score

            if score > best_score:
                best_score = score
                best_move = move

        return best_score, best_move
