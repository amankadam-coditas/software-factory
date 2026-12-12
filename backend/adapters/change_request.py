"""Collects change requests from every channel into one persistent queue.

Channels:
  inbox   any new .md or .txt file in .factory/inbox/ (operator relayed); processed files
          move to .factory/inbox/processed/
  http    POST /api/change-request {"text": ..., "operator_relayed": true}
  poller  `fetch_change_requests()` against CR_POLL_URL (event-provided; off when unset)

Duplicate text (normalized) is ignored. The queue survives a crash through
.factory/change_requests.json. The orchestrator decides what a CR interrupts; it learns
of new CRs through `add_listener`."""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Callable, Literal

import httpx

from ..models import ChangeRequest, Event, utcnow

Channel = Literal["http", "inbox", "poller", "github"]
INBOX_POLL_SEC = 2.0
POLL_SEC = 30.0
INBOX_SUFFIXES = (".md", ".txt")
MAX_CR_CHARS = 20000


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def fetch_change_requests(url: str, timeout_s: float = 10.0) -> list[str]:
    """Event-provided delivery. Accepts a JSON list of strings, a JSON list of objects with
    a `text` field, `{"change_requests": [...]}`, or a plain-text body (one CR).
    Replace this function when the real channel is known."""
    r = httpx.get(url, timeout=timeout_s)
    r.raise_for_status()
    try:
        data = r.json()
    except ValueError:
        body = r.text.strip()
        return [body] if body else []
    if isinstance(data, dict):
        data = data.get("change_requests") or data.get("items") or []
    out: list[str] = []
    for item in data if isinstance(data, list) else []:
        if isinstance(item, str) and item.strip():
            out.append(item)
        elif isinstance(item, dict) and str(item.get("text", "")).strip():
            out.append(str(item["text"]))
    return out


class ChangeRequestQueue:
    def __init__(self, factory_dir: Path, emit: Callable[[Event], None] | None = None,
                 poll_url: str = "") -> None:
        self.factory_dir = Path(factory_dir)
        self.factory_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.factory_dir / "change_requests.json"
        self.inbox = self.factory_dir / "inbox"
        self._emit = emit
        self.poll_url = poll_url.strip()
        self._items: list[ChangeRequest] = self._load()
        self._listeners: list[Callable[[ChangeRequest], None]] = []
        self._arrived = asyncio.Event()
        self._lock = asyncio.Lock()

    # ---- persistence ---------------------------------------------------------------
    def _load(self) -> list[ChangeRequest]:
        try:
            return [ChangeRequest.model_validate(x)
                    for x in json.loads(self.path.read_text(encoding="utf-8"))]
        except (OSError, ValueError):
            return []

    def save(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps([c.model_dump(mode="json") for c in self._items], indent=2),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def restore(self, items: list[ChangeRequest]) -> None:
        """Seed from RunState after a crash that lost change_requests.json."""
        known = {c.id for c in self._items}
        for c in items:
            if c.id not in known:
                self._items.append(c)
        self.save()

    # ---- intake -------------------------------------------------------------------
    def add_listener(self, fn: Callable[[ChangeRequest], None]) -> None:
        self._listeners.append(fn)

    async def submit(self, text: str, channel: Channel,
                     operator_relayed: bool) -> ChangeRequest:
        text = text.strip()
        if not text:
            raise ValueError("empty change request")
        text = text[:MAX_CR_CHARS]
        async with self._lock:
            key = normalize(text)
            for c in self._items:
                if normalize(c.text) == key:
                    self._event("cr_duplicate", cr=c.id, channel=channel)
                    return c
            cr = ChangeRequest(id=f"cr-{len(self._items) + 1}", text=text, channel=channel,
                               operator_relayed=operator_relayed)
            self._items.append(cr)
            self.save()
        self._event("cr_received", cr=cr.id, channel=channel,
                    operator_relayed=operator_relayed, text=text[:500])
        self._arrived.set()
        for fn in list(self._listeners):
            try:
                fn(cr)
            except Exception as e:  # noqa: BLE001 - a listener must not lose the CR
                self._event("error", where="cr_listener", message=f"{type(e).__name__}: {e}")
        return cr

    # ---- queue state ----------------------------------------------------------------
    def all(self) -> list[ChangeRequest]:
        return list(self._items)

    def get(self, cr_id: str) -> ChangeRequest | None:
        return next((c for c in self._items if c.id == cr_id), None)

    def pending(self) -> list[ChangeRequest]:
        return [c for c in self._items if not c.planned and not c.absorbed and not c.failed]

    def mark_planned(self, cr_id: str, task_ids: list[str], cancelled: list[str]) -> None:
        c = self.get(cr_id)
        if c is None:
            return
        c.planned, c.task_ids, c.cancelled_task_ids = True, list(task_ids), list(cancelled)
        self.save()

    def mark_absorbed(self, cr_id: str) -> None:
        c = self.get(cr_id)
        if c is None or c.absorbed:
            return
        c.planned = c.absorbed = True
        c.absorbed_at = utcnow()
        self.save()
        self._event("cr_absorbed", cr=cr_id, tasks=c.task_ids,
                    operator_relayed=c.operator_relayed)

    def mark_failed(self, cr_id: str, error: str) -> None:
        c = self.get(cr_id)
        if c is None:
            return
        c.failed, c.error = True, error
        self.save()
        self._event("cr_failed", cr=cr_id, error=error)

    @property
    def operator_relayed_count(self) -> int:
        return sum(c.operator_relayed for c in self._items)

    @property
    def absorbed_count(self) -> int:
        return sum(c.absorbed for c in self._items)

    async def wait(self, timeout_s: float) -> bool:
        """Wait for a new CR to arrive (or the timeout). True if one arrived."""
        try:
            await asyncio.wait_for(self._arrived.wait(), timeout_s)
        except asyncio.TimeoutError:
            return False
        finally:
            self._arrived.clear()
        return True

    # ---- channels ----------------------------------------------------------------
    async def scan_inbox(self, inbox: Path | None = None) -> list[ChangeRequest]:
        inbox = Path(inbox or self.inbox)
        if not inbox.is_dir():
            return []
        done_dir = inbox / "processed"
        out: list[ChangeRequest] = []
        for f in sorted(p for p in inbox.iterdir()
                        if p.is_file() and p.suffix.lower() in INBOX_SUFFIXES):
            try:
                text = f.read_text(encoding="utf-8-sig")
            except OSError:
                continue                      # still being written; next scan
            if text.strip():
                out.append(await self.submit(text, "inbox", operator_relayed=True))
            done_dir.mkdir(parents=True, exist_ok=True)
            target = done_dir / f.name
            n = 1
            while target.exists():
                target = done_dir / f"{f.stem}.{n}{f.suffix}"
                n += 1
            try:
                os.replace(f, target)
            except OSError:
                pass
        return out

    async def watch_inbox(self, inbox: Path | None = None,
                          interval_s: float = INBOX_POLL_SEC) -> None:
        inbox = Path(inbox or self.inbox)
        inbox.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                await self.scan_inbox(inbox)
            except Exception as e:  # noqa: BLE001 - the watcher must keep running
                self._event("error", where="cr_inbox", message=f"{type(e).__name__}: {e}")
            await asyncio.sleep(interval_s)

    async def poll(self, interval_s: float = POLL_SEC) -> None:
        if not self.poll_url:
            return
        while True:
            try:
                texts = await asyncio.to_thread(fetch_change_requests, self.poll_url)
                for t in texts:
                    await self.submit(t, "poller", operator_relayed=False)
            except Exception as e:  # noqa: BLE001 - polling failures never block the run
                self._event("error", where="cr_poll", message=f"{type(e).__name__}: {e}")
            await asyncio.sleep(interval_s)

    def _event(self, type_: str, **data) -> None:
        if self._emit:
            self._emit(Event(type=type_, data=data))


def drop_in_inbox(factory_dir: Path, text: str) -> Path:
    """Write a CR into the inbox atomically (used by `run_factory.py cr`)."""
    import time
    inbox = Path(factory_dir) / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    name = f"cr-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
    tmp = inbox / f".{name}.part"
    tmp.write_text(text.strip() + "\n", encoding="utf-8")
    final = inbox / f"{name}.md"
    n = 1
    while final.exists():
        final = inbox / f"{name}-{n}.md"
        n += 1
    os.replace(tmp, final)
    return final
