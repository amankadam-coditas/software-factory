"""Drives the run's state machine: SCOUT -> PLAN -> BUILD/VERIFY loop -> LISTEN.

QA, GATE, the deadline governor, the change-request queue, escalations and telemetry plug
in through the injected collaborators; M4 ships permissive no-op versions of them."""
from __future__ import annotations

import asyncio
import traceback
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from ..adapters.skills import CompiledStandards, load_standards
from ..config import Settings
from ..models import (ChangeRequest, DeadlinePhase, Event, RunState, ScoutResult, Stage,
                      Task)
from ..state_store import StateStore
from . import builder, planner
from .git_manager import GitError, GitManager, PushFailed, is_test_file
from .scout import load_scout, scout as run_scout
from .verifier import Verdict, verify

ROOT = Path(__file__).resolve().parent.parent.parent
FINAL = ("DONE", "SKIPPED", "CANCELLED")
WorkKind = Literal["task", "qa", "qa_extra", "compliance_review", "compliance_fix", "cr_task"]
ScoutFn = Callable[[Path, GitManager, Settings, Callable[[Event], None]], Awaitable[ScoutResult]]


# ---- collaborators that arrive in M5/M6 (interfaces match the spec) -----------------
class NullGovernor:
    def phase(self) -> DeadlinePhase:
        return DeadlinePhase.NORMAL

    def seconds_to_freeze(self) -> int:
        return 10 ** 9

    def may_start(self, work: WorkKind) -> bool:
        return True

    def max_fix_retries(self, configured: int) -> int:
        return configured

    def note_cr_received(self) -> None:
        pass


class NullChangeRequests:
    def pending(self) -> list[ChangeRequest]:
        return []

    def mark_absorbed(self, cr_id: str) -> None:
        pass


class NullEscalations:
    """Dark-factory behaviour: every escalation resolves to its proposed default."""
    def __init__(self, factory_dir: Path) -> None:
        self.factory_dir = factory_dir

    async def raise_(self, question: str, proposed_default: str, context: dict) -> Any:
        with open(self.factory_dir / "ASSUMPTIONS.md", "a", encoding="utf-8") as fh:
            fh.write(f"\n- [AUTO-RESOLVED] {question} -> {proposed_default}\n")
        return {"response": proposed_default, "auto_resolved": True}


class NullTelemetry:
    async def send(self, state: RunState, final: bool = False) -> None:
        pass


# ---- orchestrator --------------------------------------------------------------------
class Orchestrator:
    def __init__(self, settings: Settings, store: StateStore, git: GitManager,
                 governor: Any = None, crs: Any = None, escalations: Any = None,
                 telemetry: Any = None, *, scout_fn: ScoutFn | None = None,
                 standards: CompiledStandards | None = None) -> None:
        self.settings = settings
        self.store = store
        self.git = git
        self.repo = git.repo
        self.factory = self.repo / ".factory"
        self.governor = governor or NullGovernor()
        self.crs = crs or NullChangeRequests()
        self.escalations = escalations or NullEscalations(self.factory)
        self.telemetry = telemetry or NullTelemetry()
        self._scout_fn = scout_fn or (lambda r, g, s, e: run_scout(r, g, s, emit=e))
        self.standards = standards
        self.scout_result: ScoutResult | None = None
        self.state: RunState | None = None

    # ---- plumbing ----------------------------------------------------------------
    def emit(self, type_: str, **data: Any) -> None:
        self.store.emit_nowait(Event(type=type_, data=data))

    def checkpoint(self) -> None:
        assert self.state is not None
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
                              feature=feature, dark_mode=self.settings.DARK_FACTORY_MODE)
        self.checkpoint()
        self.emit("run_started", run_id=self.state.run_id)
        await self._drive()

    async def resume(self) -> None:
        st = self.store.load()
        if st is None:
            raise RuntimeError(f"no run to resume in {self.factory}")
        self.state = st
        self.emit("run_resumed", run_id=st.run_id, stage=st.stage)
        if st.finished:
            return
        await self._drive()

    async def shutdown(self) -> None:
        from . import opencode_runner
        try:
            await opencode_runner.get_runner().kill_current()
        except RuntimeError:
            pass
        if self.state is not None:
            self.checkpoint()
            await self.telemetry.send(self.state, final=True)

    # ---- the state machine ---------------------------------------------------------
    async def _drive(self) -> None:
        st = self.state
        assert st is not None
        try:
            if not await self._scout():
                return
            if not await self._plan():
                return
            await self._recover()
            await self._task_loop()
            await self._final_push()
            # QA and GATE arrive in M6; M4 goes straight to LISTEN with HEAD green and pushed.
            st.current_task_id = None
            st.finished = True
            self.set_stage(Stage.LISTEN)
            done = sum(t.status == "DONE" for t in st.tasks)
            self.emit("run_finished", done=done, total=len(st.tasks),
                      skipped=[t.id for t in st.tasks if t.status == "SKIPPED"],
                      last_pushed_sha=st.last_pushed_sha)
            await self.telemetry.send(st, final=True)
        except asyncio.CancelledError:
            self.checkpoint()
            raise
        except Exception as e:  # noqa: BLE001 - the run must end in a recorded state
            st.error = f"{type(e).__name__}: {e}"
            self.emit("error", where=st.stage, message=st.error,
                      traceback=traceback.format_exc()[-4000:])
            self.set_stage(Stage.FAILED)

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
        if st.plan_done:
            return True
        if not self.governor.may_start("task"):
            self.set_stage(Stage.LISTEN)
            return False
        self.set_stage(Stage.PLAN)
        if self.standards is None:
            self.standards = load_standards(ROOT / "skills")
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
        return True

    async def _recover(self) -> None:
        """After a crash: undo a half-built task and push anything committed but unpushed."""
        st = self.state
        assert st is not None
        for t in st.tasks:
            if t.status in ("RUNNING", "VERIFYING"):
                if t.base_sha:
                    await self.git.reset_hard(t.base_sha)
                t.notes.append("interrupted; restarted from its base commit on resume")
                t.retries, t.session_id = 0, None
                self.set_status(t, "PENDING", reason="resume")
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

    async def _task_loop(self) -> None:
        while True:
            if self.crs.pending():
                # M5: delta_plan absorbs the change request here and the loop restarts.
                pass
            task = self._next_task()
            if task is None:
                return
            if not self.governor.may_start("cr_task" if task.origin != "initial" else "task"):
                self.emit("deadline_stop", task=task.id, phase=self.governor.phase().value)
                return
            await self._run_task(task)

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
            return False, f"The coding agent {why} before finishing.", []
        if not outcome.diff_ok:
            return False, "The diff guard rejected the change:\n" + \
                "\n".join(f"- {v}" for v in outcome.diff_violations), outcome.diff_violations
        self.set_stage(Stage.VERIFY)
        self.set_status(task, "VERIFYING")
        assert self.scout_result is not None
        verdict: Verdict = await verify(task, self.scout_result, self.git,
                                        full=self.scout_result.test_strategy == "full",
                                        since=task.base_sha, settings=self.settings)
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
        hint = self._test_hint(task)
        outcome = await builder.build_task(task, st, git=self.git, settings=self.settings,
                                           standards=self.standards, test_hint=hint)
        task.session_id = outcome.agent.session_id or task.session_id
        retries = self.governor.max_fix_retries(self.settings.MAX_FIX_RETRIES)
        while True:
            passed, excerpt, viols = await self._check(task, outcome)
            if passed:
                await self._ship(task)
                return
            self.emit("task_failed_check", task=task.id, attempt=task.retries,
                      excerpt=excerpt[-2000:])
            if task.retries >= retries:
                break
            task.retries += 1
            self.set_stage(Stage.BUILD)
            self.set_status(task, "RUNNING", retry=task.retries)
            outcome = await builder.build_task(
                task, st, git=self.git, settings=self.settings, standards=self.standards,
                fix_context=excerpt, violations=viols, session_id=task.session_id,
                test_hint=hint)
            task.session_id = outcome.agent.session_id or task.session_id

        await self.git.reset_hard(task.base_sha)
        self.emit("rollback", task=task.id, sha=task.base_sha)
        task.notes.append(f"failed verification after {task.retries} fix attempt(s); rolled back")
        if not task.replanned:
            task.replanned = True
            self.set_status(task, "NEEDS_REPLAN")
            # M5: delta_plan scoped to this task (it may split it). Until then the task
            # is skipped after one rollback.
        task.notes.append("skipped: no replan available")
        self.set_status(task, "SKIPPED", reason="failed verification")
        st.current_task_id = None
        self.checkpoint()

    async def _ship(self, task: Task) -> None:
        st = self.state
        assert st is not None
        prefix = {"feature": "feat", "dependency": "chore", "test": "test"}.get(task.kind, "feat")
        title = " ".join(task.title.split())[:72]
        changed = await self.git.changed_files(task.base_sha or st.base_commit_sha or "HEAD")
        try:
            sha = await self.git.commit(f"{prefix}({task.id}): {title}")
        except GitError as e:
            # Nothing to commit should be caught by the diff guard; never ship silently.
            task.notes.append(f"commit failed: {e}")
            await self.git.reset_hard(task.base_sha)
            self.set_status(task, "SKIPPED", reason=str(e))
            return
        for f in changed:
            if is_test_file(f) and not self.git.is_original_test(f):
                try:
                    self.git.register_factory_test(f)
                except ValueError:
                    pass
        task.commit_sha = sha
        st.commits.append(sha)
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


def build_orchestrator(ctx: Any, *, scout_fn: ScoutFn | None = None) -> Orchestrator:
    """Wire the orchestrator from an AppContext (see backend.app.build_context)."""
    from . import opencode_runner

    s = ctx.settings
    git = GitManager(ctx.repo, s.GIT_REMOTE, s.TARGET_BRANCH, auto_push=s.AUTO_PUSH,
                     timeout_s=s.GIT_TIMEOUT_SEC, emit=ctx.store.emit_nowait)
    runner = opencode_runner.AgentRunner(s, ctx.proxy.registry, emit=ctx.store.emit_nowait)
    opencode_runner.configure(runner)
    orch = Orchestrator(s, ctx.store, git, scout_fn=scout_fn)
    ctx.extras.update(git=git, orchestrator=orch, runner=runner)
    return orch
