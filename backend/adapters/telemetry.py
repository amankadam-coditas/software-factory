"""Telemetry reporter: snapshots of the run POSTed to the event-provided endpoint.

Sent on a heartbeat and immediately (debounced to one POST per burst) on every trigger event:
stage change, deadline phase change, commit, push, task status change, change request received
or absorbed, escalation, human input and run end. A failed POST goes to
`.factory/telemetry_outbox.jsonl` and is retried, oldest first, before the next send.
Exceptions never leave this module."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import httpx

from ..config import Settings
from ..models import Event, RunState, TelemetrySnapshot, utcnow
from ..state_store import StateStore

TIMEOUT_S = 10.0
OUTBOX_MAX = 500
DEBOUNCE_S = 0.25

TRIGGERS: dict[str, str] = {
    "stage_changed": "stage_change", "phase_changed": "phase_change", "commit": "commit",
    "push": "push", "task_status": "task_status", "cr_received": "cr_received",
    "cr_absorbed": "cr_absorbed", "escalation_requested": "escalation",
    "escalation_resolved": "escalation", "human_input": "human_input",
    "run_finished": "run_end", "run_frozen": "run_end",
}


# Stage -> SDLC station, as the event's status report names them.
STATIONS: dict[str, str] = {
    "IDLE": "idle", "SCOUT": "understand", "PLAN": "plan", "BUILD": "build", "VERIFY": "test",
    "QA": "test", "GATE": "review", "LISTEN": "done", "DONE": "done", "FAILED": "failed",
    "WAITING_FOR_HUMAN": "waiting for a human",
}


def current_task(state: RunState) -> tuple[int, str]:
    """(1-based position, title) of the task in progress; else of the last finished one."""
    tasks = state.tasks
    if state.current_task_id:
        for i, t in enumerate(tasks, 1):
            if t.id == state.current_task_id:
                return i, t.title
    done = [i for i, t in enumerate(tasks, 1) if t.status in ("DONE", "SKIPPED", "CANCELLED")]
    if done:
        return done[-1], tasks[done[-1] - 1].title
    return 0, ""


def stuck_on(state: RunState) -> str:
    """The most important thing holding the run up, or "nothing"."""
    if state.stage == "WAITING_FOR_HUMAN":
        return "waiting for a human answer"
    if state.stage == "FAILED" and state.error:
        return f"run failed: {state.error[:160]}"
    t = state.task(state.current_task_id) if state.current_task_id else None
    if t is not None and t.retries:
        last = t.notes[-1][:120] if t.notes else "verification failed"
        return f"{t.id} on fix retry {t.retries}: {last}"
    if state.known_gaps:
        return f"{len(state.known_gaps)} spec test(s) still failing, dropped to keep HEAD green"
    return "nothing"


def status_text(snap: TelemetrySnapshot) -> str:
    """The plain-text status block from the event's draft protocol."""
    now = datetime.now().astimezone().strftime("%H:%M")
    head = f"# status · team {snap.team or '-'} · {now}"
    task = (f"{snap.current_task_index} of {snap.tasks_total} · {snap.current_task_title}"
            if snap.current_task_index else f"0 of {snap.tasks_total}")
    rows = [("task", task), ("station", snap.station),
            ("tests", f"{snap.tests_current_passed} of {snap.tests_total} passing"),
            ("commits", f"{snap.commits_count} so far"),
            ("cost", f"${snap.estimated_cost_usd:.2f} so far"),
            ("stuck on", snap.stuck_on)]
    return "\n".join([head, *(f"{k + ':':<10} {v}" for k, v in rows)])


class NullTelemetry:
    """Stand-in when no reporter is wired."""
    def bind(self, *_a: Any, **_k: Any) -> None:
        pass

    async def send(self, reason: str = "") -> bool:
        return False

    async def run_heartbeat(self) -> None:
        return None

    async def run_triggers(self) -> None:
        return None


class TelemetryReporter:
    def __init__(self, settings: Settings, factory_dir: Path, store: StateStore | None = None,
                 ledger: Any = None, get_state: Callable[[], RunState | None] | None = None, *,
                 governor: Any = None, client: httpx.AsyncClient | None = None,
                 debounce_s: float = DEBOUNCE_S) -> None:
        self.settings = settings
        self.factory_dir = Path(factory_dir)
        self.outbox_path = self.factory_dir / "telemetry_outbox.jsonl"
        self.store = store
        self.ledger = ledger
        self.governor = governor
        self._get_state = get_state or (lambda: None)
        self._client = client
        self._debounce_s = debounce_s
        self._lock = asyncio.Lock()
        self.last_status: int | None = None
        self.last_sent_at: str | None = None
        self.last_error: str | None = None

    def bind(self, get_state: Callable[[], RunState | None], governor: Any = None) -> None:
        self._get_state = get_state
        if governor is not None:
            self.governor = governor

    # ---- payload -------------------------------------------------------------------
    def snapshot(self, state: RunState) -> TelemetrySnapshot:
        totals = self.ledger.totals() if self.ledger is not None else None
        tasks = state.tasks
        done = sum(t.status == "DONE" for t in tasks)
        skipped = sum(t.status == "SKIPPED" for t in tasks)
        cancelled = sum(t.status == "CANCELLED" for t in tasks)
        remaining = len(tasks) - done - skipped - cancelled
        phase, to_freeze = state.deadline_phase, 10 ** 9
        if self.governor is not None:
            phase, to_freeze = self.governor.phase().value, self.governor.seconds_to_freeze()
        elif self.settings.CODE_FREEZE_AT is not None:
            to_freeze = int((self.settings.CODE_FREEZE_AT - utcnow()).total_seconds())
        absorbed = sum(1 for c in state.change_requests if c.absorbed)
        relayed = sum(1 for c in state.change_requests if c.operator_relayed)
        index, title = current_task(state)
        tests_total = state.tests_current_passed + state.tests_current_failed
        if tests_total == 0:
            tests_total = state.tests_baseline_passed
        return TelemetrySnapshot(
            team=self.settings.TEAM_NAME, station=STATIONS.get(state.stage, state.stage.lower()),
            current_task_index=index, current_task_title=title, tests_total=tests_total,
            stuck_on=stuck_on(state), human_inputs=list(state.human_inputs),
            known_gaps=len(state.known_gaps),
            run_id=state.run_id, timestamp=utcnow().isoformat(), stage=state.stage,
            deadline_phase=phase, seconds_to_freeze=to_freeze,
            active_model=(totals.last_model if totals else None),
            tasks_total=len(tasks), tasks_done=done, tasks_remaining=max(remaining, 0),
            tasks_skipped=skipped, commits_count=len(state.commits),
            latest_commit_sha=(state.commits[-1] if state.commits else None),
            latest_pushed_sha=state.last_pushed_sha,
            tests_baseline_passed=state.tests_baseline_passed,
            tests_current_passed=state.tests_current_passed,
            tests_current_failed=state.tests_current_failed,
            tests_regressions=state.tests_regressions, qa_tests_added=state.qa_tests_added,
            tokens_prompt=(totals.prompt_tokens if totals else 0),
            tokens_completion=(totals.completion_tokens if totals else 0),
            tokens_total=(totals.total_tokens if totals else 0),
            estimated_cost_usd=round(totals.cost_usd, 6) if totals else 0.0,
            llm_calls=(totals.calls if totals else 0),
            failover_events=(totals.failovers if totals else 0),
            human_interventions=state.human_interventions, operator_relayed_crs=relayed,
            change_requests_absorbed=absorbed,
            auto_resolved_escalations=state.auto_resolved_escalations)

    def format_payload(self, snap: TelemetrySnapshot) -> dict[str, Any] | str:
        """Shape the snapshot for the event endpoint, from settings only:
        TELEMETRY_FORMAT json (mapped JSON), status_text (the plain-text status block) or both
        (mapped JSON plus a `status_text` field); TELEMETRY_FIELD_MAP renames and selects keys;
        TELEMETRY_STATIC_FIELDS adds constant keys."""
        fmt = (self.settings.TELEMETRY_FORMAT or "json").strip().lower()
        if fmt == "status_text":
            return status_text(snap)
        raw = json.loads(snap.model_dump_json())
        fmap = self.settings.TELEMETRY_FIELD_MAP
        body: dict[str, Any] = ({dst: raw[src] for src, dst in fmap.items() if src in raw}
                                if fmap else raw)
        body.update(self.settings.TELEMETRY_STATIC_FIELDS)
        if fmt == "both":
            body["status_text"] = status_text(snap)
        return body

    def write_status_file(self, snap: TelemetrySnapshot) -> None:
        try:
            self.factory_dir.mkdir(parents=True, exist_ok=True)
            (self.factory_dir / "STATUS.md").write_text(status_text(snap) + "\n",
                                                        encoding="utf-8")
        except OSError:
            pass

    # ---- outbox ----------------------------------------------------------------------
    def _read_outbox(self) -> list[dict[str, Any]]:
        try:
            lines = self.outbox_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out

    def _write_outbox(self, items: list[dict[str, Any]]) -> None:
        items = items[-OUTBOX_MAX:]
        try:
            if not items:
                self.outbox_path.unlink(missing_ok=True)
                return
            self.outbox_path.parent.mkdir(parents=True, exist_ok=True)
            self.outbox_path.write_text("".join(json.dumps(i) + "\n" for i in items),
                                        encoding="utf-8")
        except OSError:
            pass

    def outbox_size(self) -> int:
        return len(self._read_outbox())

    # ---- sending -----------------------------------------------------------------------
    async def _post(self, payload: dict[str, Any] | str) -> int | None:
        text = isinstance(payload, str)
        headers = {"Content-Type": "text/plain; charset=utf-8" if text else "application/json"}
        headers.update(self.settings.TELEMETRY_EXTRA_HEADERS)
        if self.settings.TELEMETRY_API_KEY:
            headers["Authorization"] = f"Bearer {self.settings.TELEMETRY_API_KEY}"
        client = self._client or httpx.AsyncClient(timeout=TIMEOUT_S)
        try:
            if text:
                r = await client.post(self.settings.TELEMETRY_URL,
                                      content=payload.encode("utf-8"), headers=headers,
                                      timeout=TIMEOUT_S)
            else:
                r = await client.post(self.settings.TELEMETRY_URL, json=payload,
                                      headers=headers, timeout=TIMEOUT_S)
            self.last_status = r.status_code
            return r.status_code
        except Exception as e:  # noqa: BLE001 - telemetry must never raise
            self.last_status = None
            self.last_error = f"{type(e).__name__}: {e}"
            return None
        finally:
            if self._client is None:
                await client.aclose()

    def _emit(self, **data: Any) -> None:
        if self.store is not None:
            try:
                self.store.emit_nowait(Event(type="telemetry_sent", data=data))
            except Exception:  # noqa: BLE001
                pass

    async def send(self, reason: str = "heartbeat") -> bool:
        """Send the current snapshot, draining the outbox first. True if everything,
        the current snapshot included, was delivered. `.factory/STATUS.md` is refreshed
        on every call, with or without an endpoint."""
        try:
            state = self._get_state()
            if state is not None:
                self.write_status_file(self.snapshot(state))
        except Exception:  # noqa: BLE001
            pass
        if not self.settings.TELEMETRY_URL:
            return False
        try:
            async with self._lock:
                return await self._send_locked(reason)
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {e}"
            return False

    async def _send_locked(self, reason: str) -> bool:
        state = self._get_state()
        queued = self._read_outbox()
        if state is not None:
            queued.append({"reason": reason, "payload": self.format_payload(self.snapshot(state))})
        while queued:
            item = queued[0]
            code = await self._post(item["payload"])
            if code is None or not 200 <= code < 300:
                break
            queued.pop(0)
            self.last_sent_at = utcnow().isoformat()
            self._emit(status=code, reason=item.get("reason", reason), ok=True)
        if queued:
            self._write_outbox(queued)
            self._emit(status=self.last_status, reason=reason, ok=False, outbox=len(queued),
                       error=self.last_error)
            return False
        self._write_outbox([])
        return True

    # ---- background loops --------------------------------------------------------------
    async def run_heartbeat(self) -> None:
        while True:
            await asyncio.sleep(max(self.settings.TELEMETRY_INTERVAL_SEC, 1))
            await self.send("heartbeat")

    async def run_triggers(self) -> None:
        """Send on trigger events from the event bus, one POST per burst."""
        if self.store is None:
            return
        sub = self.store.subscribe()
        inbox: asyncio.Queue[Event] = asyncio.Queue()

        async def pump() -> None:   # a cancelled `anext` would close the generator, so it
            async for ev in sub:     # is only ever awaited here
                inbox.put_nowait(ev)

        pump_task = asyncio.create_task(pump())
        try:
            while True:
                ev = await inbox.get()
                reason = TRIGGERS.get(ev.type)
                if reason is None:
                    continue
                reasons = [reason]
                while True:      # collect the burst, then send once
                    try:
                        nxt = await asyncio.wait_for(inbox.get(), self._debounce_s)
                    except asyncio.TimeoutError:
                        break
                    if nxt.type in TRIGGERS:
                        reasons.append(TRIGGERS[nxt.type])
                await self.send("+".join(dict.fromkeys(reasons)))
        finally:
            pump_task.cancel()
            await asyncio.gather(pump_task, return_exceptions=True)
