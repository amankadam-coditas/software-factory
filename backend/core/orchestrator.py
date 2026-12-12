"""Drives the run's state machine: SCOUT -> PLAN -> BUILD/VERIFY loop -> LISTEN.

Cross-cutting control:
- The deadline governor is watched in the background. WRAP_UP stops new tasks; LOCKDOWN
  cancels whatever is running, resets to the last green commit, confirms the push and ends
  the run.
- Change requests are drained before every task. A CR that arrives within
  CR_INTERRUPT_WINDOW_SEC of a task's start cancels that task (reset to its base commit);
  a later one waits for the task to finish. In LISTEN a CR starts delta planning at once.
- A task that still fails after its fix retries is rolled back and replanned once (it may be
  split); if that fails too it is skipped along with its dependents.

After the task loop: QA (independent tests, committed only when green), then GATE (full
suite, contract coverage, standards checks, review), each asked of the deadline governor.
Escalations and telemetry plug in through the injected collaborators."""
from __future__ import annotations

import asyncio
import json
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..adapters.change_request import ChangeRequestQueue
from ..adapters.github_issues import GitHubIssues
from ..adapters.skills import CompiledStandards, load_standards, with_ui_kits
from ..adapters.telemetry import NullTelemetry, TelemetryReporter, status_text
from ..config import Settings
from ..models import (ChangeRequest, ContractToken, DeadlinePhase, Event, Plan, RunState, ScoutResult, Stage,
                      Task, utcnow)
from ..state_store import StateStore
from . import builder, gate, planner, qa_agent, run_report
from .deadline import DeadlineGovernor
from .escalation import EscalationManager
from .git_manager import GitError, GitManager, PushFailed, is_test_file
from .scout import load_scout, scout as run_scout
from .verifier import Verdict, verify

ROOT = Path(__file__).resolve().parent.parent.parent
FINAL = ("DONE", "SKIPPED", "CANCELLED")
ScoutFn = Callable[[Path, GitManager, Settings, Callable[[Event], None]], Awaitable[ScoutResult]]


# ---- orchestrator --------------------------------------------------------------------
class Orchestrator:
    def __init__(self, settings: Settings, store: StateStore, git: GitManager,
                 governor: DeadlineGovernor | None = None, crs: ChangeRequestQueue | None = None,
                 escalations: Any = None, telemetry: Any = None, *,
                 scout_fn: ScoutFn | None = None, standards: CompiledStandards | None = None,
                 listen: bool = False, watch_interval_s: float = 5.0,
                 inbox_interval_s: float = 2.0, listen_heartbeat_s: float = 30.0,
                 ledger: Any = None) -> None:
        self.settings = settings
        self.ledger = ledger          # scoped to this run on run()/resume(): the budget is per run
        self.store = store
        self.git = git
        self.repo = git.repo
        self.git.trail_paths = tuple(x for x in (settings.TRAIL_DIR.strip().strip("/"),
                                                 settings.TRAIL_DOC.strip()) if x)
        self.factory = self.repo / ".factory"
        self.governor = governor or DeadlineGovernor.from_settings(settings)
        self.crs = crs or ChangeRequestQueue(self.factory, emit=store.emit_nowait,
                                             poll_url=settings.CR_POLL_URL)
        self.crs.add_listener(self._on_cr)
        self.issues = GitHubIssues(self.repo, self.crs, settings, emit=store.emit_nowait)
        self.escalations = escalations or EscalationManager(settings, store, self.factory)
        if hasattr(self.escalations, "attach"):
            self.escalations.attach(self)
        self.telemetry = telemetry or NullTelemetry()
        if hasattr(self.telemetry, "bind"):
            self.telemetry.bind(lambda: self.state, self.governor)
        self._scout_fn = scout_fn or (lambda r, g, s, e: run_scout(r, g, s, emit=e))
        self.standards = standards
        self._ui_kits_merged = False
        self.scout_result: ScoutResult | None = None
        self.state: RunState | None = None
        # LISTEN waits for change requests until the freeze (or stop_listening()); without
        # it the run returns as soon as the build is idle.
        self.listen = listen
        self.watch_interval_s = watch_interval_s
        self.inbox_interval_s = inbox_interval_s
        self.listen_heartbeat_s = listen_heartbeat_s
        self._work: asyncio.Task | None = None
        self._task_job: asyncio.Task | None = None
        self._task_started: float | None = None
        self._interruptible = False
        self._interrupt_cr: str | None = None
        self._lockdown = False
        self._deferred_crs: set[str] = set()
        self.git.trailer_source = self._commit_trailers

    def _commit_trailers(self) -> dict[str, str]:
        """Run-level facts stamped on every factory commit, so the fork itself carries the
        trail: which run, which station, test totals, spend so far and human inputs."""
        st = self.state
        if st is None:
            return {}
        out = {"Factory-Run": st.run_id, "Factory-Stage": st.stage}
        total = st.tests_current_passed + st.tests_current_failed
        if total:
            out["Factory-Tests"] = f"{st.tests_current_passed}/{total} passing"
        if self.ledger is not None:
            t = self.ledger.totals()
            out["Factory-Tokens"] = str(t.total_tokens)
            out["Factory-Cost-USD"] = f"{t.cost_usd:.4f}"
            if t.last_model:
                out["Factory-Model"] = t.last_model
        out["Factory-Human-Inputs"] = str(st.human_interventions)
        return out

    # ---- plumbing ----------------------------------------------------------------
    def emit(self, type_: str, **data: Any) -> None:
        self.store.emit_nowait(Event(type=type_, data=data))

    def checkpoint(self) -> None:
        assert self.state is not None
        self.state.change_requests = self.crs.all()
        self.store.save(self.state)
        if self.state.tasks:
            planner.write_tasks(self.factory, self.state.tasks)

    def set_stage(self, stage: Stage) -> None:
        assert self.state is not None
        if self.state.stage != stage.value:
            prev = self.state.stage
            self.state.stage = stage.value
            self.emit("stage_changed", stage=stage.value, previous=prev)
        self.checkpoint()

    def set_status(self, task: Task, status: str, **extra: Any) -> None:
        task.status = status  # type: ignore[assignment]
        self.emit("task_status", task=task.id, status=status, title=task.title, **extra)
        self.checkpoint()

    # ---- entry points --------------------------------------------------------------
    async def run(self, feature: str) -> None:
        self.state = RunState(run_id=uuid.uuid4().hex[:12], repo=str(self.repo),
                              feature=feature, dark_mode=self.settings.DARK_FACTORY_MODE,
                              deadline_phase=self.governor.phase().value)
        if self.ledger is not None:
            self.ledger.begin_run(self.state.started_at)
        self.checkpoint()
        self.emit("run_started", run_id=self.state.run_id, feature=feature,
                  deadline_phase=self.state.deadline_phase,
                  seconds_to_freeze=self.governor.seconds_to_freeze())
        await self._drive()

    async def resume(self) -> None:
        st = self.store.load()
        if st is None:
            raise RuntimeError(f"no run to resume in {self.factory}")
        self.state = st
        if self.ledger is not None:
            self.ledger.begin_run(st.started_at)
        # A resume is an operator restart: a human input, logged and reported like any other.
        st.human_interventions += 1
        st.human_inputs.append({"at": utcnow().isoformat(), "kind": "restart",
                                "summary": f"run resumed by the operator at stage {st.stage}"})
        self.emit("human_input", kind="restart", stage=st.stage)
        if st.change_requests:
            self.crs.restore(st.change_requests)
        if self.crs.all():
            self.governor.note_cr_received()
        self.emit("run_resumed", run_id=st.run_id, stage=st.stage)
        if st.stage in (Stage.DONE.value, Stage.FAILED.value):
            return
        if st.finished and not self.listen:
            return
        await self._drive()

    def stop_listening(self) -> None:
        """Let a LISTEN loop end (used by tests and graceful shutdown)."""
        self.listen = False
        self.crs._arrived.set()

    async def shutdown(self) -> None:
        from . import opencode_runner
        self.stop_listening()
        try:
            await opencode_runner.get_runner().kill_current()
        except RuntimeError:
            pass
        if self.state is not None:
            self.checkpoint()
            await self.telemetry.send("shutdown")

    # ---- change-request arrival (sync callback from the queue) ---------------------
    def _on_cr(self, cr: ChangeRequest) -> None:
        self.governor.note_cr_received()
        st = self.state
        if st is None:
            return
        if cr.operator_relayed and not any(h.get("ref") == cr.id for h in st.human_inputs):
            st.human_inputs.append({"at": utcnow().isoformat(), "kind": "operator_relayed_cr",
                                    "ref": cr.id, "summary": cr.text[:200]})
            self.emit("human_input", kind="operator_relayed_cr", cr=cr.id)
        self.checkpoint()
        job = self._task_job
        if job is None or job.done() or self._task_started is None:
            return
        age = time.monotonic() - self._task_started
        if self._interruptible and age < self.settings.CR_INTERRUPT_WINDOW_SEC:
            self._interrupt_cr = cr.id
            self.emit("task_interrupted", task=st.current_task_id, cr=cr.id, age_s=round(age, 1))
            job.cancel()
        else:
            self.emit("cr_waiting", cr=cr.id, task=st.current_task_id, age_s=round(age, 1))

    # ---- deadline ----------------------------------------------------------------------
    async def _on_phase(self, prev: DeadlinePhase, new: DeadlinePhase) -> None:
        st = self.state
        assert st is not None
        st.deadline_phase = new.value
        self.emit("phase_changed", phase=new.value, previous=prev.value,
                  seconds_to_freeze=self.governor.seconds_to_freeze())
        self.checkpoint()
        if new == DeadlinePhase.LOCKDOWN and not self._lockdown:
            self._lockdown = True
            if self._work is not None and not self._work.done():
                self._work.cancel()

    async def _do_lockdown(self) -> None:
        """Kill the worker (already cancelled), reset to the last green commit, confirm
        the push, send final telemetry. HEAD only ever moves by verified commits, so the
        last green commit is HEAD without its working-tree changes."""
        st = self.state
        assert st is not None
        self.emit("lockdown_started", seconds_to_freeze=self.governor.seconds_to_freeze())
        from . import opencode_runner
        try:
            await opencode_runner.get_runner().kill_current()
        except RuntimeError:
            pass
        self.git.clear_stale_lock()
        head = await self.git.head()
        t = st.task(st.current_task_id) if st.current_task_id else None
        if t is not None and t.status in ("RUNNING", "VERIFYING"):
            if t.base_sha and head != t.base_sha and head not in st.commits:
                # Cancelled between commit and bookkeeping: the commit is verified.
                t.commit_sha = head
                st.commits.append(head)
                t.status = "DONE"
                self.emit("task_status", task=t.id, status="DONE", commit=head,
                          reason="committed before lockdown")
            else:
                t.notes.append("stopped by the deadline lockdown")
                t.status = "SKIPPED"
                self.emit("task_status", task=t.id, status="SKIPPED", reason="deadline lockdown")
        st.current_task_id = None
        await self.git.reset_hard(head)
        pushed = True
        if self.git.auto_push:
            remote = await self.git.remote_head()
            if remote != head:
                try:
                    await self.git.push()
                except PushFailed as e:
                    pushed = False
                    self.emit("error", where="lockdown", message=f"final push failed: {e}")
            if pushed:
                st.last_pushed_sha = head
                for task in st.tasks:
                    if task.status == "DONE":
                        task.pushed = True
        self._update_cr_absorption()
        if pushed:
            await self._commit_trail("freeze")
        st.finished = True
        self.set_stage(Stage.DONE)
        self.emit("run_frozen", head=head, pushed=pushed, last_pushed_sha=st.last_pushed_sha,
                  done=sum(t.status == "DONE" for t in st.tasks), total=len(st.tasks))

    # ---- the state machine ---------------------------------------------------------
    async def _drive(self) -> None:
        await self._drive_inner()
        st = self.state
        if st is not None and st.stage != Stage.DONE.value:     # a freeze already did it
            await self._commit_trail("run end")
        await self._publish_report("run end")
        # Guaranteed delivery of the final snapshot: the trigger loop is already cancelled.
        await self.telemetry.send("run_end")

    async def _drive_inner(self) -> None:
        st = self.state
        assert st is not None
        bg = [asyncio.create_task(self.governor.watch(
                  self._on_phase, self.watch_interval_s,
                  start=DeadlinePhase(st.deadline_phase))),
              asyncio.create_task(self.crs.watch_inbox(interval_s=self.inbox_interval_s)),
              asyncio.create_task(self.crs.poll()),
              asyncio.create_task(self.issues.run()),
              asyncio.create_task(self.telemetry.run_triggers()),
              asyncio.create_task(self.telemetry.run_heartbeat())]
        await asyncio.sleep(0)
        if self.governor.phase() == DeadlinePhase.LOCKDOWN:
            # Started (or resumed) past the lockdown line: no work, only the final checks.
            self._lockdown = True
            st.deadline_phase = DeadlinePhase.LOCKDOWN.value
        work = asyncio.create_task(self._drive_work())
        self._work = work
        if self._lockdown:
            work.cancel()
        try:
            await asyncio.wait({work})
        except asyncio.CancelledError:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            raise
        finally:
            self._work = None
            for t in bg:
                t.cancel()
            await asyncio.gather(*bg, return_exceptions=True)
        if work.cancelled():
            if self._lockdown:
                await self._do_lockdown()
                return
            raise asyncio.CancelledError()
        work.result()

    async def _drive_work(self) -> None:
        st = self.state
        assert st is not None
        try:
            if not await self._scout():
                return
            if await self._plan():
                await self._recover()
                await self._build_until_idle()
            elif st.stage == Stage.FAILED.value:
                return
            await self._enter_listen()
            await self._listen()
        except asyncio.CancelledError:
            self.checkpoint()
            raise
        except Exception as e:  # noqa: BLE001 - the run must end in a recorded state
            st.error = f"{type(e).__name__}: {e}"
            self.emit("error", where=st.stage, message=st.error,
                      traceback=traceback.format_exc()[-4000:])
            self.set_stage(Stage.FAILED)

    async def _build_until_idle(self) -> None:
        st = self.state
        assert st is not None
        st.finished = False
        await self._task_loop()
        await self._final_push()
        self._update_cr_absorption()
        await self._qa_and_gate()
        self._update_cr_absorption()

    async def _enter_listen(self) -> None:
        st = self.state
        assert st is not None
        st.current_task_id = None
        await self._browser_check()
        await self._commit_trail("feature shipped")
        st.finished = True
        self.set_stage(Stage.LISTEN)
        done = sum(t.status == "DONE" for t in st.tasks)
        self.emit("run_finished", done=done, total=len(st.tasks),
                  skipped=[t.id for t in st.tasks if t.status == "SKIPPED"],
                  last_pushed_sha=st.last_pushed_sha)

    async def _listen(self) -> None:
        st = self.state
        assert st is not None
        while self.listen:
            pending = self.crs.pending()
            if pending and st.plan_done:
                if self.governor.may_start("cr_task"):
                    await self._build_until_idle()
                    await self._enter_listen()
                    continue
                for c in pending:
                    if c.id not in self._deferred_crs:
                        self._deferred_crs.add(c.id)
                        self.emit("cr_deferred", cr=c.id, phase=self.governor.phase().value,
                                  reason="no new work may start before the freeze")
            await self.crs.wait(self.listen_heartbeat_s)

    async def _scout(self) -> bool:
        st = self.state
        assert st is not None
        self.set_stage(Stage.SCOUT)
        base = await self.git.setup()
        builder.ensure_junk_excluded(self.repo)
        st.base_commit_sha = st.base_commit_sha or base
        if st.scout_done:
            self.scout_result = load_scout(self.repo)
        if self.scout_result is None:
            self.scout_result = await self._scout_fn(self.repo, self.git, self.settings,
                                                     self.store.emit_nowait)
            st.scout_done = True
        if st.last_pushed_sha is None:
            st.last_pushed_sha = await self.git.remote_head() or base
        sr = self.scout_result
        st.tests_baseline_passed = sr.baseline.n_passed or sr.baseline.summary_counts.get("passed", 0)
        st.tests_current_passed = st.tests_current_passed or st.tests_baseline_passed
        if not sr.install_ok and not sr.baseline_ran:
            await self.escalations.raise_(
                "Install and baseline tests both failed.",
                "Continue; verification relies on whatever checks can run.",
                {"stacks": [s.root for s in sr.stacks]})
        self.checkpoint()
        return True

    async def _plan(self) -> bool:
        st = self.state
        assert st is not None and self.scout_result is not None
        if self.standards is None:
            self.standards = load_standards(ROOT / "skills")
        if not self._ui_kits_merged:
            self._ui_kits_merged = True
            self.standards, kits = with_ui_kits(
                self.standards, self.repo, [s.root for s in self.scout_result.stacks],
                self.settings)
            if kits:
                self.emit("ui_kit_rules", kits=[{"package": k.package, "rules": k.rules_path,
                                                 "full": k.full_path} for k in kits])
        if st.plan_done:
            return True
        if not self.governor.may_start("task"):
            self.emit("deadline_stop", stage="PLAN", phase=self.governor.phase().value)
            return False
        self.set_stage(Stage.PLAN)
        try:
            p = await planner.plan(st.feature, self.scout_result, self.standards,
                                   self.settings, repo=self.repo, emit=self.store.emit_nowait)
        except planner.PlanError as e:
            await self.escalations.raise_(
                "The planner's output was invalid after one repair.",
                "Stop the run with HEAD unchanged.", {"errors": e.errors})
            st.error = f"plan failed: {e.errors}"
            self.emit("error", where="PLAN", message=st.error)
            self.set_stage(Stage.FAILED)
            return False
        st.spec = p.spec
        st.tasks = p.tasks
        st.plan_done = True
        self.checkpoint()
        for question in p.escalations:
            await self.escalations.raise_(
                question, "Proceed with the most conservative reasonable assumption.",
                {"source": "planner"})
        return True

    async def _recover(self) -> None:
        """After a crash: undo a half-built task and push anything committed but unpushed."""
        st = self.state
        assert st is not None
        self.git.clear_stale_lock()
        for t in st.tasks:
            if t.status in ("RUNNING", "VERIFYING"):
                if t.base_sha:
                    await self.git.reset_hard(t.base_sha)
                t.notes.append("interrupted; restarted from its base commit on resume")
                t.retries, t.session_id = 0, None
                self.set_status(t, "PENDING", reason="resume")
            elif t.status == "NEEDS_REPLAN":
                if t.base_sha:
                    await self.git.reset_hard(t.base_sha)
                self.set_status(t, "SKIPPED", reason="replan interrupted by a crash")
        unpushed = [t for t in st.tasks if t.status == "DONE" and not t.pushed]
        if unpushed:
            await self._push(unpushed)

    def _next_task(self) -> Task | None:
        st = self.state
        assert st is not None
        status = {t.id: t.status for t in st.tasks}
        progress = True
        while progress:
            progress = False
            for t in st.tasks:
                if t.status != "PENDING":
                    continue
                dead = [d for d in t.depends_on if status.get(d) in ("SKIPPED", "CANCELLED")]
                if dead:
                    t.notes.append(f"skipped because dependency {dead} was skipped")
                    self.set_status(t, "SKIPPED", reason=f"dependency {dead} skipped")
                    status[t.id] = "SKIPPED"
                    progress = True
                    continue
                if all(status.get(d, "DONE") == "DONE" for d in t.depends_on):
                    return t
        for t in st.tasks:   # whatever is left waits on a cycle
            if t.status == "PENDING":
                self.set_status(t, "SKIPPED", reason="unsatisfiable dependencies")
        return None

    @staticmethod
    def _work_kind(task: Task) -> str:
        return "cr_task" if task.origin.startswith("cr-") else "task"

    async def _task_loop(self) -> None:
        while True:
            if self.crs.pending() and self.governor.may_start("cr_task"):
                await self._absorb_crs()
                continue
            task = self._next_task()
            if task is None:
                return
            if not self.governor.may_start(self._work_kind(task)):  # type: ignore[arg-type]
                self.emit("deadline_stop", task=task.id, phase=self.governor.phase().value)
                return
            await self._run_task_job(task)
            self._update_cr_absorption()

    async def _run_task_job(self, task: Task) -> None:
        """Run one task as its own asyncio task so an early CR can cancel it."""
        self._interrupt_cr = None
        job = asyncio.create_task(self._run_task(task))
        self._task_job = job
        try:
            await asyncio.wait({job})
        except asyncio.CancelledError:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            raise
        finally:
            self._task_job = None
            self._task_started = None
            self._interruptible = False
        if job.cancelled():
            if self._interrupt_cr is not None:
                await self._abandon(task, self._interrupt_cr)
                return
            raise asyncio.CancelledError()
        job.result()

    async def _abandon(self, task: Task, cr_id: str) -> None:
        st = self.state
        assert st is not None
        self.git.clear_stale_lock()
        if task.base_sha:
            await self.git.reset_hard(task.base_sha)
        self.emit("rollback", task=task.id, sha=task.base_sha, reason=f"interrupted by {cr_id}")
        task.retries, task.session_id = 0, None
        task.notes.append(f"interrupted by {cr_id}; reset to its base commit")
        st.current_task_id = None
        self.set_status(task, "PENDING", reason=f"interrupted by {cr_id}")

    # ---- change requests -------------------------------------------------------------
    def _delta_context(self, log: str) -> planner.DeltaContext:
        assert self.state is not None
        return planner.DeltaContext(self.state, git_log=log,
                                    factory_tests=sorted(self.git.factory_tests),
                                    original_tests=self.git.original_tests,
                                    stacks=self.scout_result.stacks if self.scout_result else None)

    async def _absorb_crs(self) -> None:
        st = self.state
        assert st is not None
        for cr in self.crs.pending():
            if not self.governor.may_start("cr_task"):
                return
            self.set_stage(Stage.PLAN)
            self.emit("cr_planning", cr=cr.id)
            log = await self.git.log_stat(st.base_commit_sha or "HEAD")
            try:
                p = await planner.delta_plan(cr.text, self._delta_context(log), self.settings,
                                             repo=self.repo, origin=cr.id,
                                             emit=self.store.emit_nowait)
            except planner.PlanError as e:
                await self.escalations.raise_(
                    f"The delta plan for change request {cr.id} was invalid after one repair.",
                    "Continue without this change request.", {"cr": cr.id, "errors": e.errors})
                self.crs.mark_failed(cr.id, f"delta plan invalid: {e.errors}")
                self.checkpoint()
                continue
            self._apply_delta(p, origin=cr.id)
            self.crs.mark_planned(cr.id, [t.id for t in p.tasks], p.cancel_task_ids)
            self.checkpoint()
            for question in p.escalations:
                await self.escalations.raise_(
                    question, "Proceed with the most conservative reasonable assumption.",
                    {"source": "delta_plan", "cr": cr.id})

    def _apply_delta(self, p: Plan, origin: str, replaced: Task | None = None) -> None:
        st = self.state
        assert st is not None
        for cid in p.cancel_task_ids:
            t = st.task(cid)
            if t is not None and t.status in ("PENDING", "NEEDS_REPLAN"):
                t.status = "CANCELLED"
                t.notes.append(f"cancelled: obsolete after {origin}")
                self.emit("task_status", task=t.id, status="CANCELLED", title=t.title,
                          reason=f"obsolete after {origin}")
        new_ids = [t.id for t in p.tasks]
        for t in p.tasks:
            if p.factory_tests_to_update:
                t.description += ("\n\nFactory tests whose expectations change: " +
                                  ", ".join(p.factory_tests_to_update))
            if replaced is not None:
                t.replanned = True        # a replacement is never replanned again
                t.notes.append(f"replaces {replaced.id}")
            st.tasks.append(t)
        if replaced is not None:
            for t in st.tasks:
                if replaced.id in t.depends_on:
                    t.depends_on = [x for d in t.depends_on
                                    for x in (new_ids if d == replaced.id else [d])]
        old_assumptions = set(st.spec.assumptions) if st.spec else set()
        st.spec = p.spec
        new_assumptions = [a for a in p.spec.assumptions if a not in old_assumptions]
        tokens = planner.load_tokens(self.factory)
        planner.write_artifacts(self.factory, Plan(spec=p.spec, tasks=st.tasks), tokens,
                                assumptions_heading=origin if replaced is None else
                                f"replan of {replaced.id}", new_assumptions=new_assumptions,
                                extra_escalations=p.escalations)
        for t in p.tasks:
            self.emit("task_status", task=t.id, status=t.status, title=t.title, origin=t.origin)

    def _update_cr_absorption(self) -> None:
        st = self.state
        assert st is not None
        for cr in self.crs.all():
            if not cr.planned or cr.absorbed or cr.failed:
                continue
            mine = [t for t in st.tasks if t.origin == cr.id]
            if not mine or any(t.status not in FINAL for t in mine):
                continue
            shipped = [t for t in mine if t.status == "DONE" and (t.pushed or not self.git.auto_push)]
            if shipped:
                self.crs.mark_absorbed(cr.id)
            else:
                self.crs.mark_failed(cr.id, "none of its tasks shipped")
        self.checkpoint()

    # ---- QA and gate -----------------------------------------------------------------------
    async def _qa_and_gate(self, _retest: bool = False) -> None:
        """Independent tests, then the final gate. Neither may leave HEAD red: a crash in
        either one is recorded and the green HEAD stands."""
        st = self.state
        assert st is not None and self.scout_result is not None
        if not any(t.status == "DONE" for t in st.tasks):
            return
        head = await self.git.head()
        if st.qa_head != head and self.governor.may_start("qa"):
            self.set_stage(Stage.QA)
            try:
                rep = await qa_agent.run_qa(st, git=self.git, settings=self.settings,
                                            scout=self.scout_result, governor=self.governor,
                                            standards=self.standards,
                                            emit=self.store.emit_nowait)
                if rep.committed_sha and not rep.pushed and self.git.auto_push:
                    await self._push([])
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                await self._stage_failed("QA", e, head)
            self.checkpoint()
        head = await self.git.head()
        if st.gate_head != head and self.governor.may_start("gate"):
            self.set_stage(Stage.GATE)
            try:
                rep2 = await gate.final_gate(st, git=self.git, settings=self.settings,
                                             scout=self.scout_result, standards=self.standards,
                                             governor=self.governor, run_fix=self._gate_fix,
                                             emit=self.store.emit_nowait)
                if not rep2.pushed and self.git.auto_push:
                    await self._push([])
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                await self._stage_failed("GATE", e, head)
                rep2 = None
            self.set_stage(Stage.GATE)
            self.checkpoint()
            await self._publish_report("gate")
            if (rep2 is not None and rep2.needs_tests and not _retest
                    and st.qa_rounds < self.settings.QA_MAX_ROUNDS
                    and self.governor.may_start("qa")):
                self.emit("tests_required", qa_rounds=st.qa_rounds)
                st.qa_head = None
                await self._qa_and_gate(_retest=True)

    async def _browser_check(self) -> None:
        """Open the shipped app in a real browser (advice for the trail, never a gate)."""
        if not self.settings.BROWSER_CHECK or self._lockdown \
                or self.governor.phase() == DeadlinePhase.LOCKDOWN:
            return
        from .browser_check import browser_check
        try:
            tokens_file = self.factory / "CONTRACT_TOKENS.json"
            tokens = [ContractToken.model_validate(t) for t in
                      json.loads(tokens_file.read_text(encoding="utf-8"))] \
                if tokens_file.exists() else []
            budget = (self.settings.BROWSER_START_TIMEOUT_SEC + 60 +
                      self.settings.BROWSER_PAGE_TIMEOUT_SEC * 2 *
                      (self.settings.BROWSER_MAX_PAGES + 4))
            await asyncio.wait_for(browser_check(self.repo, tokens, self.settings,
                                                 self.store.emit_nowait), budget)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self.emit("error", where="browser_check", message=f"{type(e).__name__}: {e}"[:300])

    async def _commit_trail(self, reason: str) -> None:
        """Commit and push the run trail (TRAIL_DIR and TRAIL_DOC) to the target branch, as
        the factory. Only trail paths are staged, so the code on main does not change and main
        stays green. Best effort: a failure is logged and never affects the run."""
        st = self.state
        if st is None or not self.settings.TRAIL_DIR.strip():
            return
        try:
            tel = TelemetryReporter(self.settings, self.factory, None, self.ledger,
                                    lambda: st, governor=self.governor)
            snap = tel.snapshot(st)
            models = (self.ledger.model_totals()
                      if self.ledger is not None and hasattr(self.ledger, "model_totals")
                      else None)
            files = run_report.trail_files(
                st, self.factory, self.settings, status=status_text(snap),
                totals=self.ledger.totals() if self.ledger is not None else None, models=models)
            for rel, data in files.items():
                target = self.repo / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            try:
                sha = await self.git.commit(f"chore(factory): run trail, {reason}",
                                            paths=list(self.git.trail_paths), force=True)
            except GitError as e:
                if "nothing to commit" in str(e):
                    return
                raise
            pushed = False
            if self.git.auto_push:
                try:
                    await self.git.push()
                    pushed = True
                    st.last_pushed_sha = sha
                except PushFailed as e:
                    self.emit("error", where="trail", message=f"trail push failed: {e}"[:300])
            self.emit("trail_committed", sha=sha, files=len(files), reason=reason, pushed=pushed)
            self.checkpoint()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self.emit("error", where="trail", message=f"{type(e).__name__}: {e}"[:300])

    async def _publish_report(self, reason: str) -> None:
        """Push RUN_REPORT.md and the run's artifacts to REPORT_BRANCH, so the fork carries
        the trail. Best effort: a failure is logged and never affects the run."""
        st = self.state
        branch = self.settings.REPORT_BRANCH.strip()
        if st is None or not branch:
            return
        try:
            tel = TelemetryReporter(self.settings, self.factory, None, self.ledger,
                                    lambda: st, governor=self.governor)
            snap = tel.snapshot(st)
            tel.write_status_file(snap)
            files = run_report.report_files(
                st, self.factory, self.settings, status=status_text(snap),
                totals=self.ledger.totals() if self.ledger is not None else None)
            await self.git.publish_report(files, branch,
                                          f"report({st.run_id}): {reason}, stage {st.stage}")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self.emit("error", where="report", message=f"{type(e).__name__}: {e}"[:300])

    async def _stage_failed(self, where: str, exc: Exception, head: str) -> None:
        self.emit("error", where=where, message=f"{type(exc).__name__}: {exc}",
                  traceback=traceback.format_exc()[-4000:])
        self.git.clear_stale_lock()
        try:
            await self.git.reset_hard(head)
        except GitError:
            pass

    async def _gate_fix(self, task: Task) -> bool:
        """Run a gate-created fix task through the normal build, verify, ship pipeline."""
        st = self.state
        assert st is not None
        st.tasks.append(task)
        self.emit("task_status", task=task.id, status=task.status, title=task.title,
                  origin="gate")
        await self._run_task_job(task)
        self._update_cr_absorption()
        self.set_stage(Stage.GATE)
        return task.status == "DONE"

    # ---- one task ------------------------------------------------------------------------
    def _test_hint(self, task: Task) -> str:
        sr = self.scout_result
        cmds = []
        for s in (sr.stacks if sr else []):
            if s.test_cmd:
                runner = {"pytest": "python -m pytest", "vitest": "npx vitest run",
                          "jest": "npx jest"}.get(s.test_runner, "npm test")
                cmds.append(f"`{runner} {' '.join(task.test_targets)}`")
        return " or ".join(cmds) or ", ".join(task.test_targets)

    async def _check(self, task: Task, outcome: builder.BuildOutcome) -> tuple[bool, str, list[str]]:
        """Verification after a build. Returns (passed, error_excerpt, violations)."""
        a = outcome.agent
        if a.timed_out or a.budget_exhausted:
            why = "timed out" if a.timed_out else "ran out of its token/turn budget"
            return False, (f"The coding agent {why} before finishing. Do not install packages "
                           "or run the full test suite; write the files first, then run only "
                           "the task's test targets."), []
        if not a.ok and not outcome.changed_files:
            # Failed and produced nothing: report the real reason so the retry can act on it.
            return False, f"The coding agent {a.failure_reason} and changed no files.", []
        if not outcome.diff_ok:
            return False, "The diff guard rejected the change:\n" + \
                "\n".join(f"- {v}" for v in outcome.diff_violations), outcome.diff_violations
        self.set_stage(Stage.VERIFY)
        self.set_status(task, "VERIFYING")
        assert self.scout_result is not None
        verdict: Verdict = await verify(task, self.scout_result, self.git,
                                        full=self.scout_result.test_strategy == "full",
                                        since=task.base_sha, settings=self.settings)
        st = self.state
        if self.scout_result.test_strategy == "full":
            st.tests_current_passed = verdict.run.n_passed
            st.tests_current_failed = verdict.run.n_failed
        st.tests_regressions = len(verdict.regressions)
        self.emit("test_run", stage="VERIFY", task=task.id, passed=verdict.passed,
                  n_passed=verdict.run.n_passed, n_failed=verdict.run.n_failed,
                  regressions=verdict.regressions, new_failures=verdict.new_failures,
                  reasons=verdict.reasons)
        return verdict.passed, verdict.error_excerpt, []

    async def _run_task(self, task: Task) -> None:
        st = self.state
        assert st is not None
        task.base_sha = await self.git.head()
        task.retries = 0
        st.current_task_id = task.id
        self.set_stage(Stage.BUILD)
        self.set_status(task, "RUNNING")
        self._task_started = time.monotonic()
        self._interruptible = True
        hint = self._test_hint(task)
        outcome = await builder.build_task(task, st, git=self.git, settings=self.settings,
                                           standards=self.standards, test_hint=hint)
        task.session_id = outcome.agent.session_id or task.session_id
        excerpt = ""
        while True:
            passed, excerpt, viols = await self._check(task, outcome)
            if passed:
                self._interruptible = False
                await self._ship(task)
                return
            self.emit("task_failed_check", task=task.id, attempt=task.retries,
                      excerpt=excerpt[-2000:])
            # Re-read each round: LEAN allows one fix, WRAP_UP and later none.
            if task.retries >= self.governor.max_fix_retries(self.settings.MAX_FIX_RETRIES):
                break
            task.retries += 1
            self.set_stage(Stage.BUILD)
            self.set_status(task, "RUNNING", retry=task.retries)
            outcome = await builder.build_task(
                task, st, git=self.git, settings=self.settings, standards=self.standards,
                fix_context=excerpt, violations=viols, session_id=task.session_id,
                test_hint=hint)
            task.session_id = outcome.agent.session_id or task.session_id

        self._interruptible = False
        await self.git.reset_hard(task.base_sha)
        self.emit("rollback", task=task.id, sha=task.base_sha)
        task.notes.append(f"failed verification after {task.retries} fix attempt(s); rolled back")
        st.current_task_id = None
        if not task.replanned and self.governor.may_start(self._work_kind(task)):  # type: ignore[arg-type]
            task.replanned = True
            self.set_status(task, "NEEDS_REPLAN")
            if await self._replan(task, excerpt):
                return
            task.notes.append("replan failed")
        elif not task.replanned:
            task.notes.append("no time left to replan")
        self.set_status(task, "SKIPPED", reason="failed verification")
        self.checkpoint()

    async def _replan(self, task: Task, excerpt: str) -> bool:
        """One delta plan scoped to a failed task; it may split it. True if replaced."""
        st = self.state
        assert st is not None
        self.set_stage(Stage.PLAN)
        brief = {k: getattr(task, k) for k in builder.TASK_FIELDS}
        request = (f"Task {task.id} ({task.title}) failed verification after {task.retries} "
                   f"fix attempt(s) and was rolled back.\n\nTask:\n```json\n"
                   f"{json.dumps(brief, indent=1)}\n```\n\nLast failure:\n```text\n"
                   f"{excerpt.strip()[-3000:] or '(no output)'}\n```\n\nReplace this task "
                   "with 1 to 3 tasks that avoid this failure. Do not cancel other tasks.")
        log = await self.git.log_stat(st.base_commit_sha or "HEAD")
        try:
            p = await planner.delta_plan(request, self._delta_context(log), self.settings,
                                         repo=self.repo, origin=task.origin, replan_task=task,
                                         emit=self.store.emit_nowait)
        except planner.PlanError as e:
            self.emit("replan_failed", task=task.id, errors=e.errors)
            return False
        p.cancel_task_ids = []
        task.status = "CANCELLED"
        task.notes.append(f"replaced by {[t.id for t in p.tasks]}")
        self.emit("task_status", task=task.id, status="CANCELLED", title=task.title,
                  reason=f"replaced by {[t.id for t in p.tasks]}")
        self._apply_delta(p, origin=task.origin, replaced=task)
        self.checkpoint()
        return True

    async def _ship(self, task: Task) -> None:
        st = self.state
        assert st is not None
        prefix = {"feature": "feat", "dependency": "chore", "test": "test"}.get(task.kind, "feat")
        title = " ".join(task.title.split())[:72]
        changed = await self.git.changed_files(task.base_sha or st.base_commit_sha or "HEAD")
        try:
            extra = {"Factory-Model": task.model} if task.model else {}
            if self.ledger is not None:
                u = self.ledger.task_usage(task.id)
                extra["Factory-Task-Tokens"] = str(getattr(u, "total_tokens", 0) or 0)
            sha = await self.git.commit(f"{prefix}({task.id}): {title}", trailers=extra)
        except GitError as e:
            # Nothing to commit should be caught by the diff guard; never ship silently.
            task.notes.append(f"commit failed: {e}")
            await self.git.reset_hard(task.base_sha)
            self.set_status(task, "SKIPPED", reason=str(e))
            return
        task.commit_sha = sha
        st.commits.append(sha)
        for f in changed:
            if is_test_file(f) and not self.git.is_original_test(f):
                try:
                    self.git.register_factory_test(f)
                except ValueError:
                    pass
        st.current_task_id = None
        self.set_status(task, "DONE", commit=sha)
        await self._push([task])

    async def _push(self, tasks: list[Task]) -> None:
        st = self.state
        assert st is not None
        try:
            await self.git.push()
        except PushFailed as e:
            await self.escalations.raise_(
                "Push failed after retries.",
                "Keep committing locally and retry the push at the end of the run.",
                {"error": str(e)})
            return
        head = await self.git.head()
        for t in tasks:
            t.pushed = self.git.auto_push
        if self.git.auto_push:
            st.last_pushed_sha = head
        self.checkpoint()

    async def _final_push(self) -> None:
        st = self.state
        assert st is not None
        unpushed = [t for t in st.tasks if t.status == "DONE" and not t.pushed]
        if unpushed and self.git.auto_push:
            await self._push(unpushed)


def build_orchestrator(ctx: Any, *, scout_fn: ScoutFn | None = None,
                       listen: bool = True) -> Orchestrator:
    """Wire the orchestrator from an AppContext (see backend.app.build_context)."""
    from . import opencode_runner

    s = ctx.settings
    git = GitManager(ctx.repo, s.GIT_REMOTE, s.TARGET_BRANCH, auto_push=s.AUTO_PUSH,
                     timeout_s=s.GIT_TIMEOUT_SEC, emit=ctx.store.emit_nowait)
    runner = opencode_runner.AgentRunner(s, ctx.proxy.registry, emit=ctx.store.emit_nowait)
    opencode_runner.configure(runner)
    governor = DeadlineGovernor.from_settings(s)
    escalations = EscalationManager(s, ctx.store, ctx.factory_dir)
    telemetry = TelemetryReporter(s, ctx.factory_dir, ctx.store, ctx.ledger, governor=governor)
    orch = Orchestrator(s, ctx.store, git, governor, ctx.extras.get("crs"),
                        escalations=escalations, telemetry=telemetry,
                        scout_fn=scout_fn, listen=listen, ledger=ctx.ledger)
    ctx.extras.update(git=git, orchestrator=orch, runner=runner, governor=governor,
                      crs=orch.crs, escalations=escalations, telemetry=telemetry)
    return orch
