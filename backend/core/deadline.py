"""Deadline governor: which phase the run is in and what work may still start.

Phases are measured against the effective freeze, `CODE_FREEZE_AT - SAFETY_MARGIN_MIN`:

    NORMAL    everything
    LEAN      25 min left: no LLM compliance review, one QA pass, at most one fix retry
    WRAP_UP   15 min left: no new task starts
    LOCKDOWN   8 min left: kill the worker, reset to the last green commit, confirm the push

With `cr_expected` and no CR received yet, optional work is refused once less than
`reserve_for_cr_min` minutes remain before WRAP_UP, so the change request finds time."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Literal

from ..config import Settings
from ..models import DeadlinePhase

WorkKind = Literal["task", "qa", "qa_extra", "compliance_review", "compliance_fix", "cr_task",
                   "gate"]

LEAN_MIN, WRAP_UP_MIN, LOCKDOWN_MIN = 25, 15, 8   # defaults; Settings overrides them
OPTIONAL: frozenset[str] = frozenset({"qa_extra", "compliance_fix"})
ORDER = [DeadlinePhase.NORMAL, DeadlinePhase.LEAN, DeadlinePhase.WRAP_UP, DeadlinePhase.LOCKDOWN]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class DeadlineGovernor:
    def __init__(self, freeze_at: datetime | None, safety_margin_min: int,
                 reserve_for_cr_min: int, cr_expected: bool,
                 clock: Callable[[], datetime] = _utcnow, *, lean_min: int = LEAN_MIN,
                 wrap_up_min: int = WRAP_UP_MIN, lockdown_min: int = LOCKDOWN_MIN) -> None:
        if freeze_at is not None and freeze_at.tzinfo is None:
            raise ValueError("CODE_FREEZE_AT must carry a timezone offset")
        if not 0 <= lockdown_min < wrap_up_min < lean_min:
            raise ValueError("deadline thresholds must satisfy LOCKDOWN_MIN < WRAP_UP_MIN < LEAN_MIN")
        self.lean_min, self.wrap_up_min, self.lockdown_min = lean_min, wrap_up_min, lockdown_min
        self.freeze_at = freeze_at
        self.safety_margin = timedelta(minutes=safety_margin_min)
        self.reserve_for_cr = timedelta(minutes=reserve_for_cr_min)
        self.cr_expected = cr_expected
        self.clock = clock
        self.cr_received = False

    @classmethod
    def from_settings(cls, s: Settings,
                      clock: Callable[[], datetime] = _utcnow) -> "DeadlineGovernor":
        return cls(s.CODE_FREEZE_AT, s.SAFETY_MARGIN_MIN, s.RESERVE_FOR_CR_MIN,
                   s.CR_EXPECTED, clock, lean_min=s.LEAN_MIN, wrap_up_min=s.WRAP_UP_MIN,
                   lockdown_min=s.LOCKDOWN_MIN)

    # ---- time -----------------------------------------------------------------
    def _effective_left(self) -> timedelta | None:
        if self.freeze_at is None:
            return None
        return (self.freeze_at - self.safety_margin) - self.clock()

    def seconds_to_freeze(self) -> int:
        """Seconds to the real freeze (not the effective one); huge when none is set."""
        if self.freeze_at is None:
            return 10 ** 9
        return int((self.freeze_at - self.clock()).total_seconds())

    def phase(self) -> DeadlinePhase:
        left = self._effective_left()
        if left is None:
            return DeadlinePhase.NORMAL
        minutes = left.total_seconds() / 60
        if minutes <= self.lockdown_min:
            return DeadlinePhase.LOCKDOWN
        if minutes <= self.wrap_up_min:
            return DeadlinePhase.WRAP_UP
        if minutes <= self.lean_min:
            return DeadlinePhase.LEAN
        return DeadlinePhase.NORMAL

    def in_cr_reserve(self) -> bool:
        """True while optional work must yield to a change request that has not come yet."""
        left = self._effective_left()
        if left is None or not self.cr_expected or self.cr_received:
            return False
        to_wrap_up = left - timedelta(minutes=self.wrap_up_min)
        return to_wrap_up < self.reserve_for_cr

    # ---- decisions --------------------------------------------------------------
    def may_start(self, work: WorkKind) -> bool:
        ph = self.phase()
        if work == "gate":     # reports and verifies a green HEAD; starts nothing new itself
            return ph != DeadlinePhase.LOCKDOWN
        if ph in (DeadlinePhase.WRAP_UP, DeadlinePhase.LOCKDOWN):
            return False
        if ph == DeadlinePhase.LEAN and work in ("qa_extra", "compliance_review"):
            return False
        if work in OPTIONAL and self.in_cr_reserve():
            return False
        return True

    def max_fix_retries(self, configured: int) -> int:
        ph = self.phase()
        if ph == DeadlinePhase.NORMAL:
            return configured
        if ph == DeadlinePhase.LEAN:
            return min(configured, 1)
        return 0

    def note_cr_received(self) -> None:
        self.cr_received = True

    # ---- background watch ---------------------------------------------------------
    async def watch(self, on_change: Callable[[DeadlinePhase, DeadlinePhase], Awaitable[None] | None],
                    interval_s: float = 5.0, start: DeadlinePhase | None = None) -> None:
        """Calls `on_change(previous, new)` on every phase transition. Runs until cancelled.
        Phases only move forward, so a clock that jumps back never un-freezes the run."""
        current = start or self.phase()
        while True:
            ph = self.phase()
            if ORDER.index(ph) > ORDER.index(current):
                prev, current = current, ph
                res = on_change(prev, ph)
                if asyncio.iscoroutine(res):
                    await res
            await asyncio.sleep(interval_s)
