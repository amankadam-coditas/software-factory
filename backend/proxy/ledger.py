"""Append-only usage ledger (.factory/ledger.jsonl) with in-memory aggregates."""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel

from ..models import LedgerEntry


class TaskUsage(BaseModel):
    task_id: str
    turns: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LedgerTotals(BaseModel):
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    failovers: int = 0
    errors: int = 0
    last_model: str | None = None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class Ledger:
    """Usage for the current run, plus the project's lifetime totals.

    ledger.jsonl keeps every run of the project, so the budget, /api/state, telemetry and
    per-task usage (task ids like T-01 repeat across runs) count only rows written since the
    current run began: `since`, set from the run's `started_at` by `begin_run`. With no run
    (`since` is None) every row counts.
    """

    def __init__(self, path: Path | None, since: datetime | None = None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._since = _aware(since)
        self._all = LedgerTotals()
        self._totals = LedgerTotals()
        self._tasks: dict[str, TaskUsage] = {}
        self._models: dict[str, LedgerTotals] = {}
        self._replay()

    def _entries(self) -> list[LedgerEntry]:
        if not (self.path and self.path.exists()):
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(LedgerEntry.model_validate_json(line))
            except ValueError:
                continue
        return out

    def _replay(self) -> None:
        self._all, self._totals, self._tasks = LedgerTotals(), LedgerTotals(), {}
        self._models = {}
        for e in self._entries():
            self._apply(e)

    def _in_run(self, e: LedgerEntry) -> bool:
        return self._since is None or _aware(e.ts) >= self._since

    @staticmethod
    def _add(t: LedgerTotals, e: LedgerEntry) -> None:
        t.calls += 1
        t.prompt_tokens += e.prompt_tokens
        t.completion_tokens += e.completion_tokens
        t.cached_tokens += e.cached_tokens
        t.cost_usd += e.cost_usd
        t.failovers += e.failovers
        if e.status >= 400 or e.error:
            t.errors += 1
        t.last_model = e.model or t.last_model

    def _apply(self, e: LedgerEntry) -> None:
        self._add(self._all, e)
        if not self._in_run(e):
            return
        self._add(self._totals, e)
        if e.model:
            self._add(self._models.setdefault(e.model, LedgerTotals()), e)
        u = self._tasks.setdefault(e.task_id, TaskUsage(task_id=e.task_id))
        u.turns += 1
        u.prompt_tokens += e.prompt_tokens
        u.completion_tokens += e.completion_tokens
        u.cost_usd += e.cost_usd

    def begin_run(self, since: datetime) -> None:
        """Scope totals to the run that started at `since` (a new run, or one being resumed)."""
        with self._lock:
            self._since = _aware(since)
            self._replay()

    @property
    def since(self) -> datetime | None:
        return self._since

    def record(self, entry: LedgerEntry) -> None:
        with self._lock:
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(entry.model_dump_json() + "\n")
            self._apply(entry)

    def totals(self) -> LedgerTotals:
        """The current run's usage: what the budget is checked against."""
        with self._lock:
            return self._totals.model_copy()

    def model_totals(self) -> dict[str, LedgerTotals]:
        """The current run's usage per upstream model."""
        with self._lock:
            return {m: t.model_copy() for m, t in self._models.items()}

    def project_totals(self) -> LedgerTotals:
        """Every run of the project."""
        with self._lock:
            return self._all.model_copy()

    def task_usage(self, task_id: str) -> TaskUsage:
        with self._lock:
            u = self._tasks.get(task_id)
            return u.model_copy() if u else TaskUsage(task_id=task_id)


def _aware(d: datetime | None) -> datetime | None:
    if d is None:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
