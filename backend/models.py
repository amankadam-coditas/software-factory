"""Pydantic models shared across modules (see spec: Data contracts)."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Stage(str, Enum):
    IDLE = "IDLE"
    SCOUT = "SCOUT"
    PLAN = "PLAN"
    BUILD = "BUILD"
    VERIFY = "VERIFY"
    QA = "QA"
    GATE = "GATE"
    LISTEN = "LISTEN"
    WAITING_FOR_HUMAN = "WAITING_FOR_HUMAN"
    DONE = "DONE"
    FAILED = "FAILED"


class DeadlinePhase(str, Enum):
    NORMAL = "NORMAL"
    LEAN = "LEAN"
    WRAP_UP = "WRAP_UP"
    LOCKDOWN = "LOCKDOWN"


TaskStatus = Literal["PENDING", "RUNNING", "VERIFYING", "DONE", "NEEDS_REPLAN",
                     "SKIPPED", "CANCELLED"]


class Task(BaseModel):
    id: str
    title: str
    description: str
    kind: Literal["feature", "dependency", "test"] = "feature"
    origin: str = "initial"
    depends_on: list[str] = []
    target_files: list[str]
    contract_tokens: list[str] = []
    acceptance_ref: list[str] = []
    standards_rules: list[str] = []
    test_targets: list[str]
    status: TaskStatus = "PENDING"
    retries: int = 0
    model: str | None = None
    session_id: str | None = None
    base_sha: str | None = None
    commit_sha: str | None = None
    pushed: bool = False
    replanned: bool = False
    notes: list[str] = []


class AcceptanceCriterion(BaseModel):
    id: str
    given: str
    when: str
    then: str


class PlanOutput(BaseModel):
    """What the plan agent must return as JSON."""
    feature_summary: str
    scope_in: list[str]
    scope_out: list[str]
    acceptance: list[AcceptanceCriterion]
    contracts: list[str]
    standards_matrix: list[str] = []
    tasks: list[Task]
    assumptions: list[str] = []
    escalations: list[str] = []


class DeltaPlanOutput(PlanOutput):
    """What the plan agent returns for a change request or a task replan: the full
    updated spec, only the *new* tasks, and what the change makes obsolete."""
    cancel_task_ids: list[str] = []
    factory_tests_to_update: list[str] = []


class Spec(BaseModel):
    feature_summary: str
    scope_in: list[str] = []
    scope_out: list[str] = []
    acceptance: list[AcceptanceCriterion] = []
    contracts: list[str] = []
    standards_matrix: list[str] = []
    assumptions: list[str] = []


class Plan(BaseModel):
    spec: Spec
    tasks: list[Task]
    cancel_task_ids: list[str] = []
    factory_tests_to_update: list[str] = []
    escalations: list[str] = []


class ContractToken(BaseModel):
    token: str
    kind: str
    source: str = "feature"


class TestResult(BaseModel):
    __test__ = False  # not a pytest class
    id: str                                   # "path::name" or "path::suite name"
    file: str | None = None
    name: str
    outcome: Literal["passed", "failed", "error", "skipped"]
    message: str = ""
    duration_s: float = 0.0


class TestRun(BaseModel):
    __test__ = False
    results: list[TestResult] = []
    exit_code: int | None = None
    timed_out: bool = False
    coarse: bool = False
    duration_s: float = 0.0
    output_tail: str = ""
    command: list[str] = []
    stack_root: str = "."
    # Counts parsed from the summary line when no structured output exists (coarse runs).
    summary_counts: dict[str, int] = {}

    @property
    def passed_ids(self) -> set[str]:
        return {r.id for r in self.results if r.outcome == "passed"}

    @property
    def failed_ids(self) -> set[str]:
        return {r.id for r in self.results if r.outcome in ("failed", "error")}

    @property
    def n_passed(self) -> int:
        return len(self.passed_ids)

    @property
    def n_failed(self) -> int:
        return len(self.failed_ids)

    @property
    def ok(self) -> bool:
        return not self.timed_out and self.exit_code == 0


class ChangeRequest(BaseModel):
    id: str
    text: str
    channel: Literal["http", "inbox", "poller", "github"]
    operator_relayed: bool = False
    received_at: datetime = Field(default_factory=utcnow)
    absorbed: bool = False
    absorbed_at: datetime | None = None
    # Lifecycle beyond the spec's minimum: planned once delta planning scheduled its
    # tasks, absorbed once those tasks are final with at least one shipped.
    planned: bool = False
    task_ids: list[str] = []
    cancelled_task_ids: list[str] = []
    failed: bool = False
    error: str | None = None


class Escalation(BaseModel):
    id: str
    question: str
    proposed_default: str
    context: dict[str, Any] = {}
    raised_at: datetime = Field(default_factory=utcnow)
    response: str | None = None
    auto_resolved: bool = False


class Event(BaseModel):
    ts: datetime = Field(default_factory=utcnow)
    type: str
    data: dict[str, Any] = {}


class LedgerEntry(BaseModel):
    ts: datetime = Field(default_factory=utcnow)
    key: str
    task_id: str
    stage: str
    tier: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    cost_source: Literal["upstream", "price_table", "estimate", "none"] = "none"
    latency_ms: int = 0
    status: int = 0
    stream: bool = False
    failovers: int = 0
    error: str | None = None


class KeyInfo(BaseModel):
    key: str
    task_id: str
    stage: str
    tier: Literal["coding", "fast"]
    optional: bool = False
    cr_task: bool = False
    pinned_model: str | None = None
    revoked: bool = False


class RunState(BaseModel):
    run_id: str
    repo: str
    feature: str
    stage: str = Stage.IDLE.value
    started_at: datetime = Field(default_factory=utcnow)
    base_commit_sha: str | None = None
    last_pushed_sha: str | None = None
    tasks: list[Task] = []
    change_requests: list[ChangeRequest] = []
    human_interventions: int = 0
    auto_resolved_escalations: int = 0
    # Checkpoint data beyond the spec's minimum, needed for resume.
    deadline_phase: str = DeadlinePhase.NORMAL.value
    current_task_id: str | None = None
    plan_done: bool = False
    scout_done: bool = False
    commits: list[str] = []
    dark_mode: bool = True
    finished: bool = False
    spec: Spec | None = None
    error: str | None = None
    # Telemetry and stage bookkeeping (M6).
    tests_baseline_passed: int = 0
    tests_current_passed: int = 0
    tests_current_failed: int = 0
    tests_regressions: int = 0
    qa_tests_added: int = 0
    qa_rounds: int = 0
    qa_head: str | None = None       # HEAD after the last QA pass; QA reruns only on new work
    gate_head: str | None = None     # HEAD after the last gate; the gate reruns only on new work
    # Every human action, typed: {"at", "kind", "summary"}. Kinds: escalation_answer,
    # operator_relayed_cr, restart.
    human_inputs: list[dict[str, Any]] = []
    # QA tests written from the spec that still fail and had to be dropped: {"id", "reason"}.
    known_gaps: list[dict[str, str]] = []

    def task(self, task_id: str) -> Task | None:
        return next((t for t in self.tasks if t.id == task_id), None)


class QAReport(BaseModel):
    round: int = 1
    files: list[str] = []
    tests_written: int = 0
    tests_kept: list[str] = []
    tests_dropped: list[dict[str, str]] = []     # {"id", "reason"}
    known_gaps: list[dict[str, str]] = []        # dropped spec tests the code still fails
    triage: str = ""                              # what happened to the failures
    builder_fix: str = "not needed"               # not needed | shipped | rolled_back | skipped
    committed_sha: str | None = None
    fix_commit_sha: str | None = None             # the QA fix, committed before the tests
    pushed: bool = False
    skipped_reason: str | None = None
    notes: list[str] = []


class GateReport(BaseModel):
    head: str | None = None
    suite_ok: bool = True
    suite_reasons: list[str] = []
    n_passed: int = 0
    n_failed: int = 0
    regressions: list[str] = []
    contracts_present: list[str] = []
    contracts_missing: list[str] = []
    findings: list[dict[str, Any]] = []           # Finding dicts plus a `source`
    fix_tasks: list[str] = []
    llm_review: str = "not run"                   # not run | ran | refused | failed
    pushed: bool = False
    notes: list[str] = []
    needs_tests: bool = False                     # feature shipped without any factory test

    @property
    def blockers(self) -> list[dict[str, Any]]:
        return [f for f in self.findings if f.get("severity") == "BLOCKER"]


class TelemetrySnapshot(BaseModel):
    run_id: str
    timestamp: str
    stage: str
    deadline_phase: str
    seconds_to_freeze: int
    active_model: str | None
    tasks_total: int
    tasks_done: int
    tasks_remaining: int
    tasks_skipped: int
    commits_count: int
    latest_commit_sha: str | None
    latest_pushed_sha: str | None
    tests_baseline_passed: int
    tests_current_passed: int
    tests_current_failed: int
    tests_regressions: int
    qa_tests_added: int
    tokens_prompt: int
    tokens_completion: int
    tokens_total: int
    estimated_cost_usd: float
    llm_calls: int
    failover_events: int
    human_interventions: int
    operator_relayed_crs: int
    change_requests_absorbed: int
    auto_resolved_escalations: int
    # Status-report shape (event slides): who, where in the plan, and what blocks it.
    team: str = ""
    station: str = ""
    current_task_index: int = 0
    current_task_title: str = ""
    tests_total: int = 0
    stuck_on: str = "nothing"
    human_inputs: list[dict[str, Any]] = []
    known_gaps: int = 0


RESULT_FILE = "{RESULT_FILE}"   # placeholder in StackInfo.test_cmd, replaced per run


class StackInfo(BaseModel):
    root: str                                   # package root relative to the repo, "." for top
    language: Literal["python", "node", "other"]
    install_cmd: list[str] | None = None        # the install command that succeeded
    test_cmd: list[str] | None = None           # with per-test reporter flags; see RESULT_FILE
    test_runner: Literal["pytest", "vitest", "jest", "npm", "unknown"] = "unknown"
    lint_cmd: list[str] | None = None           # changed files are appended
    typecheck_cmd: list[str] | None = None
    typecheck_takes_files: bool = False
    build_cmd: list[str] | None = None
    python: str | None = None                   # interpreter used for this stack
    test_dirs: list[str] = []
    requirements: list[str] = []                # requirement files to install, relative to root
    pytest_args: list[str] = []                 # project options found in Makefile, tox or CI
    default_targets: list[str] = []             # paths the project runs by default (full runs)
    env: dict[str, str] = {}                    # env vars the project's test script sets
    notes: list[str] = []


class ScoutResult(BaseModel):
    stacks: list[StackInfo]
    install_ok: bool
    baseline: TestRun
    baseline_runs: dict[str, TestRun] = {}      # per stack root
    known_failing: set[str] = set()
    env_blocked: set[str] = set()
    full_suite_seconds: float = 0.0
    test_strategy: Literal["full", "targeted"] = "full"
    services_started: list[str] = []

    @property
    def baseline_ran(self) -> bool:
        return any(r.results or r.summary_counts for r in self.baseline_runs.values()) or \
            bool(self.baseline.results)


class BrowserPage(BaseModel):
    path: str
    via: Literal["goto", "click"] = "goto"
    status: int | None = None
    title: str = ""
    screenshot: str = ""                      # relative to .factory/
    console_errors: list[str] = []
    page_errors: list[str] = []
    sign_in_wall: bool = False


class BrowserReport(BaseModel):
    """The factory's own real-browser check of the running app (warnings, never a gate)."""
    base_url: str = ""
    pages: list[BrowserPage] = []
    testids_found: list[str] = []
    testids_missing: list[str] = []
    servers: list[str] = []                   # commands started
    prep: list[str] = []                      # preparation steps and their outcome
    signed_in: bool | None = None             # None: no sign-in wall met
    skipped_reason: str | None = None
    error: str | None = None
