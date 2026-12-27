"""Spending limits, checked before every provider call (never after the money is spent)."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from texoflow.errors import BudgetError


@dataclass
class Budget:
    """A cost cap for a run, an agent or a node. Children also count against their parents.

    A limit of 0 means "spend no money": models that cost nothing may still be used.

    Each call goes through ``reserve`` before it starts and ``settle`` when it ends, however it
    ends, so calls that run at the same time see each other.
    """

    max_cost_usd: float | None = None
    label: str = "this run"
    where: str = "limits.max_cost_usd in the flow"
    """The setting this limit comes from, for the error that says how to raise it."""
    otherwise: str = "use a cheaper model"
    """What helps besides raising it."""
    parent: Budget | None = None
    spent: float = field(default=0.0)
    others: Callable[[], float] | None = None
    """Money spent elsewhere that counts too (for the daily limit: other runs today)."""
    reserved: float = 0.0
    """What the paid calls in flight now, here and in every child, are estimated to cost."""
    calls: int = 0
    """How many calls those are."""

    def reserve(self, estimate: float, node: str | None = None) -> bool:
        """Set ``estimate`` aside for a call about to start; False means wait for one to end.

        ``estimate`` is 0 only for models that cost nothing. Raises BudgetError when the money is
        spent, or when a call that costs money meets a limit of 0. Otherwise, at every level:

        - With no other call in flight, a call may start even if its estimate is more than what
          is left. An estimate is a guess, usually a high one, and refusing on a guess would make
          small budgets useless. It can go over by that one call at most.
        - Next to other calls it must fit beside their estimates, so that calls started together
          cannot go over together. It waits instead of failing, because the others will most
          likely cost less than estimated.
        """
        fits = [
            not level.calls or level.reserved + estimate <= left
            for level, left in self._limits(node, free=not estimate)
        ]
        if not estimate:  # free: nothing to set aside, and nothing to wait for
            return True
        if not all(fits):
            return False
        for level in self._levels():
            level.reserved += estimate
            level.calls += 1
        return True

    def settle(self, estimate: float, cost: float) -> None:
        """A call ended: its cost takes the place of the estimate that was set aside."""
        if estimate:
            for level in self._levels():
                level.calls -= 1
                # Exactly zero again after the last one: rounding errors must not add up.
                level.reserved = level.reserved - estimate if level.calls else 0.0
        self.add(cost)

    def add(self, cost: float) -> None:
        """Record money spent here and in every parent."""
        if not math.isfinite(cost) or cost < 0:
            raise ValueError(f"a cost must be a finite, non-negative number, not {cost!r}")
        for level in self._levels():
            level.spent += cost

    def _levels(self) -> Iterator[Budget]:
        budget: Budget | None = self
        while budget is not None:
            yield budget
            budget = budget.parent

    def _limits(self, node: str | None, *, free: bool) -> Iterator[tuple[Budget, float]]:
        """Each level that has a limit and what is left of it; BudgetError if that is nothing.

        A ``free`` call passes a limit of 0, unless a model that was taken to be free turned out
        to cost something: then this level has spent money that it must not spend.
        """
        for level in self._levels():
            limit = level.max_cost_usd
            if limit is None:
                continue
            if limit == 0 and not level.spent:
                if free:
                    continue
                raise BudgetError(
                    f"The cost limit for {level.label} is $0, so only models that cost nothing "
                    "may be used, and this one is not free.",
                    "Use a model that runs on this computer, for example with Ollama, or raise "
                    f"{level.where}.",
                    node=node,
                )
            spent = level.spent + (level.others() if level.others is not None else 0.0)
            if spent >= limit:
                raise BudgetError(
                    f"The cost limit for {level.label} (${limit:.4f}) is reached: "
                    f"${spent:.4f} spent.",
                    f"Raise {level.where}, or {level.otherwise}.",
                    node=node,
                )
            yield level, limit - spent

    def child(self, max_cost_usd: float | None, label: str, where: str = "") -> Budget:
        """A limit inside this one: what is spent there is spent here too."""
        return Budget(max_cost_usd=max_cost_usd, label=label, where=where, parent=self)


def day_start(now: float | None = None) -> float:
    """Local midnight before ``now`` (a timestamp): where 'today' begins for the daily limit."""
    moment = datetime.fromtimestamp(time.time() if now is None else now, tz=UTC).astimezone()
    return moment.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def daily(
    limit: float | None, spent_today: Callable[[], float], *, spent: float = 0.0
) -> Budget | None:
    """The project's daily budget; ``spent_today`` counts every other run since midnight."""
    if limit is None:
        return None
    return Budget(
        max_cost_usd=limit,
        label="today in this project",
        where="limits.max_cost_usd_per_day in texo.toml",
        otherwise="wait until tomorrow",
        spent=spent,
        others=spent_today,
    )


def tightest(*limits: float | None) -> float | None:
    """The smallest limit that is set (None when none are)."""
    present = [x for x in limits if x is not None]
    return min(present) if present else None
