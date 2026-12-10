"""Append-only usage ledger (.factory/ledger.jsonl) with in-memory aggregates."""
from __future__ import annotations

import threading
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
    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._totals = LedgerTotals()
        self._tasks: dict[str, TaskUsage] = {}
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    self._apply(LedgerEntry.model_validate_json(line))
                except ValueError:
                    continue

    def _apply(self, e: LedgerEntry) -> None:
        t = self._totals
        t.calls += 1
        t.prompt_tokens += e.prompt_tokens
        t.completion_tokens += e.completion_tokens
        t.cached_tokens += e.cached_tokens
        t.cost_usd += e.cost_usd
        t.failovers += e.failovers
        if e.status >= 400 or e.error:
            t.errors += 1
        t.last_model = e.model or t.last_model
        u = self._tasks.setdefault(e.task_id, TaskUsage(task_id=e.task_id))
        u.turns += 1
        u.prompt_tokens += e.prompt_tokens
        u.completion_tokens += e.completion_tokens
        u.cost_usd += e.cost_usd

    def record(self, entry: LedgerEntry) -> None:
        with self._lock:
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(entry.model_dump_json() + "\n")
            self._apply(entry)

    def totals(self) -> LedgerTotals:
        with self._lock:
            return self._totals.model_copy()

    def task_usage(self, task_id: str) -> TaskUsage:
        with self._lock:
            u = self._tasks.get(task_id)
            return u.model_copy() if u else TaskUsage(task_id=task_id)
