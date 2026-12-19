"""Spending limits, checked before every provider call (never after the money is spent)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from texoflow.errors import BudgetError


@dataclass
class Budget:
    """A cost cap for a run, an agent or a node. Children also count against their parents."""

    max_cost_usd: float | None = None
    label: str = "this run"
    fix: str = "Raise limits.max_cost_usd in the flow, or use a cheaper model."
    parent: Budget | None = None
    spent: float = field(default=0.0)

    def check(self, node: str | None = None) -> None:
        """Raise BudgetError if this budget or any parent is used up."""
        budget: Budget | None = self
        while budget is not None:
            limit = budget.max_cost_usd
            if limit is not None and budget.spent >= limit:
                raise BudgetError(
                    f"The cost limit for {budget.label} (${limit:.4f}) is reached: "
                    f"${budget.spent:.4f} spent.",
                    budget.fix,
                    node=node,
                )
            budget = budget.parent

    def add(self, cost: float) -> None:
        """Record money spent here and in every parent."""
        if not math.isfinite(cost) or cost < 0:
            raise ValueError(f"a cost must be a finite, non-negative number, not {cost!r}")
        budget: Budget | None = self
        while budget is not None:
            budget.spent += cost
            budget = budget.parent

    def child(self, max_cost_usd: float | None, label: str, fix: str) -> Budget:
        return Budget(max_cost_usd=max_cost_usd, label=label, fix=fix, parent=self)


def tightest(*limits: float | None) -> float | None:
    """The smallest limit that is set (None when none are)."""
    present = [x for x in limits if x is not None]
    return min(present) if present else None
