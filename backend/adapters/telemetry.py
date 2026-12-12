"""Telemetry reporter: snapshots of the run POSTed to the event-provided endpoint.

Sent on a heartbeat and immediately (debounced to one POST per burst) on every trigger event:
stage change, deadline phase change, commit, push, task status change, change request received
or absorbed, escalation, human input and run end. A failed POST goes to
`.factory/telemetry_outbox.jsonl` and is retried, oldest first, before the next send.
Exceptions never leave this module."""
from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import httpx

from ..config import Settings
from ..models import Event, RunState, TelemetrySnapshot, utcnow
from ..state_store import StateStore

TIMEOUT_S = 5.0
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


# ---- Factory Floor event protocol -------------------------------------------------------
FLOOR_STAGES = ["scout", "plan", "build", "verify", "qa", "gate", "listen", "done"]
FLOOR_NOW: dict[str, str] = {
    "IDLE": "Starting up", "SCOUT": "Installing and running the baseline tests",
    "PLAN": "Planning the feature into tasks", "QA": "Writing and running acceptance tests",
    "GATE": "Second check of the final diff before push",
    "LISTEN": "Feature shipped; watching for new issues", "DONE": "Finished",
    "WAITING_FOR_HUMAN": "Waiting for a human answer",
}


def floor_stage(stage: str) -> str | None:
    s = stage.lower()
    return "scout" if s == "idle" else (s if s in FLOOR_STAGES else None)


def floor_status(stage: str) -> str:
    return {"WAITING_FOR_HUMAN": "waiting_on_human", "FAILED": "blocked",
            "LISTEN": "done", "DONE": "done"}.get(stage, "working")


def floor_now(snap: TelemetrySnapshot, error: str | None = None) -> str:
    if snap.stage == "FAILED":
        text = f"Stopped: {error or snap.stuck_on}"
    elif snap.stage in ("BUILD", "VERIFY") and snap.current_task_index:
        verb = "Building" if snap.stage == "BUILD" else "Testing"
        text = f"{verb} task {snap.current_task_index}/{snap.tasks_total}: {snap.current_task_title}"
        if snap.stuck_on.startswith("T-") and "fix retry" in snap.stuck_on:
            text += " (fixing a failed check)"
    else:
        text = FLOOR_NOW.get(snap.stage, snap.station)
    return " ".join(text.split())[:200]


def public_repo_url(remote: str) -> str:
    """A remote URL fit for a public screen: https, no user, password or token."""
    from urllib.parse import urlsplit, urlunsplit
    remote = remote.strip()
    m = re.match(r"^[\w.-]+@([\w.-]+):(.+?)(?:\.git)?$", remote)
    if m:
        return f"https://{m.group(1)}/{m.group(2)}"
    u = urlsplit(remote)
    if u.scheme not in ("http", "https") or not u.hostname:
        return ""
    host = u.hostname + (f":{u.port}" if u.port else "")
    path = u.path[:-4] if u.path.endswith(".git") else u.path
    return urlunsplit(("https", host, path, "", ""))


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
        self.agents_active = 0
        self._floor_started = False          # the pipeline message went through
        self._floor_status: str | None = None   # status of the last delivered message
        self._last_post = 0.0                # monotonic time of the last POST
        self._repo_url: str | None = None    # target repo's public URL, looked up once

    @property
    def floor(self) -> bool:
        return (self.settings.TELEMETRY_FORMAT or "").strip().lower() == "factory_floor"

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

    def floor_payload(self, snap: TelemetrySnapshot, reason: str = "heartbeat",
                      state: RunState | None = None) -> dict[str, Any]:
        """One Factory Floor event: every message repeats the stages, so any single one is
        enough for the screen, and counts are running totals."""
        status = floor_status(snap.stage)
        reasons = set(reason.split("+"))
        # `done` only when the work shipped (LISTEN, or DONE at the freeze): a failed run
        # stays `blocked`, so the screen never shows a finish for nothing delivered.
        if status == "done" and (self._floor_status != "done" or "run_end" in reasons):
            kind = "done"
        elif not self._floor_started:
            kind = "pipeline"
        elif "stage_change" in reasons:
            kind = "stage_change"
        elif "human_input" in reasons:
            kind = "human_intervention"
        else:
            kind = "heartbeat"
        body: dict[str, Any] = {"type": kind, "stages": FLOOR_STAGES, "status": status,
                                "now": floor_now(snap, state.error if state else None),
                                "agents_active": self.agents_active,
                                "human_interventions": snap.human_interventions,
                                "tests": {"passed": snap.tests_current_passed,
                                          "failed": snap.tests_current_failed}}
        stage = "done" if kind == "done" else floor_stage(snap.stage)
        if stage:
            body["stage"] = stage
        if snap.tasks_total:
            body["progress"] = {"done": snap.tasks_done, "total": snap.tasks_total}
        if kind == "human_intervention" and snap.human_inputs:
            last = snap.human_inputs[-1]
            text = f"{last.get('kind', 'input')}: {last.get('summary', '')}" \
                if isinstance(last, dict) else str(last)
            body["message"] = " ".join(text.split())[:200]
        if kind == "done":
            sha = (snap.latest_pushed_sha or "")[:7]
            body["message"] = (f"{snap.tasks_done}/{snap.tasks_total} tasks shipped, "
                               f"{snap.tests_current_passed} tests passing"
                               + (f", main at {sha}" if sha else ""))[:200]
        if self.ledger is not None:
            totals = self.ledger.totals()
            models = (self.ledger.model_totals() if hasattr(self.ledger, "model_totals")
                      else {})
            by_model = []
            for name, t in sorted(models.items()):
                row: dict[str, Any] = {"model": name, "input_tokens": t.prompt_tokens,
                                       "output_tokens": t.completion_tokens,
                                       "cache_read_tokens": t.cached_tokens}
                if t.cost_usd > 0:
                    row["cost_usd"] = round(t.cost_usd, 4)
                by_model.append(row)
            body["usage"] = {"llm_calls": totals.calls, "by_model": by_model}
        if self._repo_url:
            body["links"] = {"repo": self._repo_url}
        body.update(self.settings.TELEMETRY_STATIC_FIELDS)
        return body

    async def _lookup_repo_url(self) -> None:
        if self._repo_url is not None:
            return
        self._repo_url = ""
        try:
            proc = await asyncio.create_subprocess_exec(
                "git", "remote", "get-url", self.settings.GIT_REMOTE,
                cwd=str(self.factory_dir.parent), stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), self.settings.GIT_TIMEOUT_SEC)
            if proc.returncode == 0:
                self._repo_url = public_repo_url(out.decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001 - a link is nice to have
            pass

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
            if r.status_code >= 400:
                self.last_error = f"HTTP {r.status_code}: {r.text[:300]}"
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

    async def _send_floor(self, reason: str) -> bool:
        """Factory Floor: no outbox (a stale snapshot would overwrite newer totals); a lost
        message is replaced by the next one, and a lost `done` is retried as `done`."""
        state = self._get_state()
        if state is None:
            return False
        await self._lookup_repo_url()
        payload = self.floor_payload(self.snapshot(state), reason, state)
        gap = self.settings.TELEMETRY_MIN_GAP_SEC - (time.monotonic() - self._last_post)
        if gap > 0:
            await asyncio.sleep(gap)
        self._last_post = time.monotonic()
        code = await self._post(payload)
        ok = code is not None and 200 <= code < 300
        if ok:
            self._floor_started = True
            self._floor_status = payload["status"]
            self.last_sent_at = utcnow().isoformat()
        elif payload["type"] == "done":
            self._floor_status = None            # the next send is a `done` again
        self._emit(status=code, reason=reason, ok=ok, type=payload["type"],
                   **({} if ok else {"error": self.last_error}))
        return ok

    async def _send_locked(self, reason: str) -> bool:
        if self.floor:
            return await self._send_floor(reason)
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

    def _count_agents(self, ev: Event) -> None:
        if ev.type == "agent_started":
            self.agents_active += 1
        elif ev.type == "agent_finished":
            self.agents_active = max(self.agents_active - 1, 0)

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
                self._count_agents(ev)
                reason = TRIGGERS.get(ev.type)
                if reason is None:
                    continue
                reasons = [reason]
                while True:      # collect the burst, then send once
                    try:
                        nxt = await asyncio.wait_for(inbox.get(), self._debounce_s)
                    except asyncio.TimeoutError:
                        break
                    self._count_agents(nxt)
                    if nxt.type in TRIGGERS:
                        reasons.append(TRIGGERS[nxt.type])
                await self.send("+".join(dict.fromkeys(reasons)))
        finally:
            pump_task.cancel()
            await asyncio.gather(pump_task, return_exceptions=True)
