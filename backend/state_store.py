"""Run state persistence and the in-process event bus."""
from __future__ import annotations

import asyncio
import json
import os
from collections import deque
from pathlib import Path
from typing import AsyncIterator

from .models import Event, RunState

REPLAY_SIZE = 200
SUBSCRIBER_QUEUE_MAX = 2000


class StateStore:
    def __init__(self, factory_dir: Path) -> None:
        self.factory_dir = Path(factory_dir)
        self.factory_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.factory_dir / "state.json"
        self.events_path = self.factory_dir / "events.jsonl"
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self._recent: deque[Event] = deque(maxlen=REPLAY_SIZE)
        self._load_recent()

    # ---- state -------------------------------------------------------------
    def load(self) -> RunState | None:
        if not self.state_path.exists():
            return None
        try:
            return RunState.model_validate_json(self.state_path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return None

    def save(self, state: RunState) -> None:
        """Atomic write: tmp file, fsync, rename over the previous state."""
        tmp = self.state_path.with_suffix(".json.tmp")
        data = state.model_dump_json(indent=2)
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.state_path)

    # ---- events ------------------------------------------------------------
    def _load_recent(self) -> None:
        if not self.events_path.exists():
            return
        try:
            lines = self.events_path.read_text(encoding="utf-8").splitlines()[-REPLAY_SIZE:]
        except OSError:
            return
        for line in lines:
            try:
                self._recent.append(Event.model_validate_json(line))
            except ValueError:
                continue

    def emit_nowait(self, event: Event) -> None:
        with open(self.events_path, "a", encoding="utf-8") as fh:
            fh.write(event.model_dump_json() + "\n")
        self._recent.append(event)
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()  # drop oldest for slow clients rather than block the run
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(event)

    async def emit(self, event: Event) -> None:
        self.emit_nowait(event)

    async def event(self, type_: str, **data) -> None:
        self.emit_nowait(Event(type=type_, data=data))

    def recent(self) -> list[Event]:
        return list(self._recent)

    def subscribe(self, replay: bool = False) -> AsyncIterator[Event]:
        """One queue per subscriber. The queue is registered immediately."""
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize=SUBSCRIBER_QUEUE_MAX)
        backlog = list(self._recent) if replay else []
        self._subscribers.add(q)

        async def _iter() -> AsyncIterator[Event]:
            try:
                for ev in backlog:
                    yield ev
                while True:
                    yield await q.get()
            finally:
                self._subscribers.discard(q)

        return _iter()
