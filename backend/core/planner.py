"""Turns the feature request into a spec and a task list with OpenCode's read-only
`plan` agent (`plan`), and updates that plan for a change request or a failed task
(`delta_plan`)."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from ..adapters.skills import CompiledStandards
from ..config import Settings
from ..models import (ContractToken, DeltaPlanOutput, Event, Plan, PlanOutput, RunState,
                      ScoutResult, Spec, StackInfo, Task)
from . import opencode_runner
from .contract_tokens import extract, missing_from
from .opencode_runner import AgentResult
from .prompting import render
from .test_results import is_under

MIN_TASKS, MAX_TASKS = 2, 6
# Task fields the orchestrator owns; the plan agent never sees or sets them.
RUNTIME_FIELDS = ("status", "retries", "model", "session_id", "base_sha", "commit_sha",
                  "pushed", "replanned", "notes")


class PlanError(RuntimeError):
    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or []


def plan_schema() -> dict[str, Any]:
    schema = PlanOutput.model_json_schema()
    task = schema.get("$defs", {}).get("Task", {})
    for f in RUNTIME_FIELDS:
        task.get("properties", {}).pop(f, None)
    if "required" in task:
        task["required"] = [r for r in task["required"] if r not in RUNTIME_FIELDS]
    return schema


def extract_last_json_object(text: str) -> dict | None:
    """The last top-level JSON object in `text` (fenced or bare)."""
    dec = json.JSONDecoder()
    last: dict | None = None
    i = 0
    while True:
        i = text.find("{", i)
        if i < 0:
            return last
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        if isinstance(obj, dict):
            last = obj
        i = end


def _agent_texts(result: AgentResult) -> list[str]:
    texts = [result.final_text]
    parts = [(e.get("part") or {}).get("text", "") for e in result.events
             if e.get("type") == "text" and isinstance(e.get("part"), dict)]
    texts.append("\n".join(p for p in parts if p))
    return texts


def _norm_path(p: str) -> str:
    p = p.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def normalize(out: PlanOutput, origin: str | None = None) -> PlanOutput:
    defaults = Task(id="x", title="x", description="x", target_files=[], test_targets=[])
    for t in out.tasks:
        for f in RUNTIME_FIELDS:
            # copy: mutable defaults (notes) must never be one list shared by every task
            setattr(t, f, copy.deepcopy(getattr(defaults, f)))
        t.id = t.id.strip()
        t.target_files = list(dict.fromkeys(_norm_path(p) for p in t.target_files if p.strip()))
        t.test_targets = list(dict.fromkeys(_norm_path(p) for p in t.test_targets if p.strip()))
        t.depends_on = [d.strip() for d in t.depends_on if d.strip()]
        if origin is not None:
            t.origin = origin
    return out


def untested_roots(stacks: list[StackInfo] | None) -> list[str]:
    """Roots of stacks with no test runner: their tasks are proven by build/typecheck only."""
    return [st.root for st in stacks or [] if not st.test_cmd]


DOC_SUFFIXES = (".md", ".mdx", ".rst", ".txt")


def is_docs_only(task: Task) -> bool:
    return bool(task.target_files) and all(f.lower().endswith(DOC_SUFFIXES)
                                           for f in task.target_files)


def readme_path(repo: Path) -> str:
    """The top-level README's real name (the listing, not a case-blind lookup)."""
    try:
        names = {p.name.lower(): p.name for p in Path(repo).iterdir() if p.is_file()}
    except OSError:
        names = {}
    for want in ("readme.md", "readme.mdx", "readme.rst", "readme.txt", "readme"):
        if want in names:
            return names[want]
    return "README.md"


def with_readme_task(tasks: list[Task], repo: Path, summary: str) -> list[Task]:
    """The hand-in includes an updated README: unless a task already edits it, add a last
    docs-only task that documents the feature."""
    readme = readme_path(repo)
    if any(f.lower() == readme.lower() for t in tasks for f in t.target_files):
        return tasks
    n = 1 + max((int(t.id[2:]) for t in tasks if t.id[2:].isdigit()), default=0)
    doc = Task(id=f"T-{n:02d}", title="Document the feature in the README",
               description=(f"Update {readme} so a reader learns the new feature: what it does "
                            f"({' '.join(summary.split())[:300]}), its API endpoints and "
                            "request/response shapes, the screens and how to reach them, and "
                            "any new commands or settings. Keep the existing sections; add or "
                            "extend a section for this feature. Change no other file."),
               target_files=[readme], test_targets=[],
               depends_on=[t.id for t in tasks])
    return [*tasks, doc]


def needs_test_targets(task: Task, stacks: list[StackInfo] | None) -> bool:
    """A task must name test targets unless it only edits docs, or every file it touches
    lies in a stack that has no test runner (for example a frontend with only a build)."""
    if is_docs_only(task):
        return False
    if not stacks or not task.target_files:
        return True

    def tested(path: str) -> bool:
        owners = [st for st in stacks if is_under(path, st.root)]
        if not owners:
            return True
        return bool(max(owners, key=lambda st: len(st.root.strip("."))).test_cmd)

    return any(tested(f) for f in task.target_files)


def check_plan(out: PlanOutput, tokens: list[ContractToken],
               stacks: list[StackInfo] | None = None, strict: bool = True) -> list[str]:
    """strict: what the planner is asked to fix. strict=False: only the defects the factory
    cannot repair itself (see `resolve_soft`)."""
    errors: list[str] = []
    n = len(out.tasks)
    if not (MIN_TASKS if strict else 1) <= n <= MAX_TASKS:
        errors.append(f"the plan has {n} tasks; it must have between {MIN_TASKS} and {MAX_TASKS}")
    ids = [t.id for t in out.tasks]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        errors.append(f"duplicate task ids: {dupes}")
    seen: set[str] = set()
    for t in out.tasks:
        if strict and not t.test_targets and needs_test_targets(t, stacks):
            errors.append(f"task {t.id} has no test_targets")
        if not t.target_files:
            errors.append(f"task {t.id} has no target_files")
        for d in t.depends_on:
            if d not in ids:
                errors.append(f"task {t.id} depends on unknown task {d}")
            elif d not in seen:
                errors.append(f"task {t.id} depends on {d}, which is not an earlier task")
        seen.add(t.id)
    missing = missing_from(tokens, "\n".join(out.contracts))
    if missing:
        errors.append("these contract tokens are missing from `contracts` (copy them "
                      f"verbatim): {missing}")
    return errors


def _parse(result: AgentResult, tokens: list[ContractToken],
           stacks: list[StackInfo] | None = None) -> tuple[PlanOutput | None, list[str]]:
    obj = None
    for text in _agent_texts(result):
        obj = extract_last_json_object(text or "")
        if obj is not None:
            break
    if obj is None:
        why = "the agent timed out" if result.timed_out else (
            "the agent ran out of budget" if result.budget_exhausted else
            "no JSON object was found at the end of the answer")
        return None, [why]
    try:
        out = normalize(PlanOutput.model_validate(obj))
    except ValidationError as e:
        return None, [f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()[:20]]
    return out, check_plan(out, tokens, stacks)


def resolve_soft(tasks: list, contracts: list[str], tokens: list[ContractToken],
                 stacks: list[StackInfo] | None, label: str,
                 existing_ids: set[str] | frozenset = frozenset()) -> list[str]:
    """After the planner's repair tries, fix in place what the factory can fix itself
    without weakening any check, and return the [AUTO-RESOLVED] lines for ASSUMPTIONS.md:
    missing contract tokens become a verbatim contract, dependencies on unknown or later
    tasks are dropped, and a task that names no test files is verified by the full test
    suite of the packages it touches (empty test_targets means a full run)."""
    auto: list[str] = []
    missing = missing_from(tokens, "\n".join(contracts))
    if missing:
        contracts.append(f"Identifiers from {label}, used verbatim: " +
                         ", ".join(f"`{m}`" for m in missing))
        auto.append(f"[AUTO-RESOLVED] The {label} plan omitted contract tokens {missing}; "
                    "they were added to the contracts verbatim.")
    earlier = set(existing_ids)
    for t in tasks:
        bad = [d for d in t.depends_on if d not in earlier]
        if bad:
            t.depends_on = [d for d in t.depends_on if d in earlier]
            auto.append(f"[AUTO-RESOLVED] {t.id} depended on {bad}, which are not earlier "
                        "tasks; those dependencies were dropped (tasks run in plan order).")
        if not t.test_targets and needs_test_targets(t, stacks):
            auto.append(f"[AUTO-RESOLVED] {t.id} ({t.title}) names no test files: it is "
                        "verified by the full test suite of the packages it touches, plus "
                        "type check and build, and QA writes acceptance tests for it.")
        earlier.add(t.id)
    return auto


REPAIR = """Your plan was rejected by the factory's validator:

{errors}

Fix every problem and answer again with the complete corrected plan: exactly one JSON
object matching the same schema, and no prose after it."""


async def plan(feature: str, scout: ScoutResult, standards: CompiledStandards,
               settings: Settings, *, repo: Path,
               emit: Callable[[Event], None] | None = None) -> Plan:
    repo = Path(repo)
    factory = repo / ".factory"
    factory.mkdir(exist_ok=True)

    def log(type_: str, **data) -> None:
        if emit:
            emit(Event(type=type_, data=data))

    tokens = extract(feature, "feature")
    (factory / "CONTRACT_TOKENS.json").write_text(
        json.dumps([t.model_dump() for t in tokens], indent=2), encoding="utf-8")
    repo_map_path = factory / "REPO_MAP.md"
    repo_map = repo_map_path.read_text(encoding="utf-8") if repo_map_path.exists() else \
        "(no repository map; explore the repository yourself)"
    prompt = render("plan.md", feature=feature.strip(), tokens=tokens, repo_map=repo_map,
                    standards_summary=standards.summary, standards_rules=standards.rules,
                    untested_roots=untested_roots(scout.stacks),
                    schema=json.dumps(plan_schema(), indent=1))

    result = await opencode_runner.run_agent(
        prompt, agent="plan", tier="coding", repo=repo, task_id="PLAN", stage="PLAN",
        timeout_s=settings.PLAN_TIMEOUT_SEC)
    out, errors = _parse(result, tokens, scout.stacks)
    attempt = 1
    while errors and attempt <= settings.PLAN_REPAIR_ATTEMPTS:
        log("plan_rejected", errors=errors, attempt=attempt)
        attempt += 1
        result = await opencode_runner.run_agent(
            REPAIR.format(errors="\n".join(f"- {e}" for e in errors)), agent="plan",
            tier="coding", repo=repo, task_id="PLAN", stage="PLAN",
            timeout_s=settings.PLAN_TIMEOUT_SEC, session_id=result.session_id)
        out2, errors2 = _parse(result, tokens, scout.stacks)
        if out2 is not None or out is None:
            out, errors = out2, errors2
    if errors:
        log("plan_rejected", errors=errors, attempt=attempt)

    auto: list[str] = []
    if out is not None and errors:
        auto = resolve_soft(out.tasks, out.contracts, tokens, scout.stacks, "request")
        errors = check_plan(out, tokens, scout.stacks, strict=False)
        if not errors:
            log("plan_auto_resolved", resolved=auto)
    if out is None or errors:
        raise PlanError(f"planner output invalid after {attempt - 1} repair(s)", errors)

    tasks = list(out.tasks)
    if standards.dependencies:
        dep = Task(id="T-00", title="Install standards dependencies", kind="dependency",
                   description="Add these dependencies with the repo's package manager: " +
                   ", ".join(f"{d.name}{d.spec}" for d in standards.dependencies),
                   target_files=[], test_targets=[])
        for t in tasks:
            t.depends_on = ["T-00", *t.depends_on]
        tasks.insert(0, dep)
    if settings.README_TASK:
        tasks = with_readme_task(tasks, repo, out.feature_summary)

    spec = Spec(feature_summary=out.feature_summary, scope_in=out.scope_in,
                scope_out=out.scope_out, acceptance=out.acceptance, contracts=out.contracts,
                standards_matrix=out.standards_matrix, assumptions=out.assumptions + auto)
    result_plan = Plan(spec=spec, tasks=tasks, escalations=out.escalations)
    write_artifacts(factory, result_plan, tokens)
    log("plan_ready", tasks=[t.id for t in tasks], contracts=len(spec.contracts))
    return result_plan


def write_artifacts(factory: Path, p: Plan, tokens: list[ContractToken], *,
                    assumptions_heading: str | None = None,
                    new_assumptions: list[str] | None = None,
                    extra_escalations: list[str] | None = None) -> None:
    """Write INCEPTION_SPEC.md, TASKS.json and ASSUMPTIONS.md. With `assumptions_heading`
    (a delta plan) ASSUMPTIONS.md is appended to, so escalation records survive."""
    s = p.spec
    lines = ["# Inception spec", "", s.feature_summary, "", "## Scope in", ""]
    lines += [f"- {x}" for x in s.scope_in] or ["- (none)"]
    lines += ["", "## Scope out", ""] + ([f"- {x}" for x in s.scope_out] or ["- (none)"])
    lines += ["", "## Acceptance criteria", ""]
    lines += [f"{i}. **{ac.id}** Given {ac.given}, when {ac.when}, then {ac.then}"
              for i, ac in enumerate(s.acceptance, 1)] or ["(none)"]
    lines += ["", "## Contracts", ""] + [f"- {c}" for c in s.contracts]
    lines += ["", "## Contract tokens", ""] + [f"- `{t.token}` ({t.kind})" for t in tokens]
    lines += ["", "## Standards matrix", ""]
    lines += [f"- {r}" for r in s.standards_matrix] or ["- No standards pack rules apply."]
    lines += ["", "## Tasks", ""]
    lines += [f"- {t.id} {t.title} — files: {', '.join(t.target_files) or '-'}; tests: "
              f"{', '.join(t.test_targets)}" for t in p.tasks]
    (factory / "INCEPTION_SPEC.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_tasks(factory, p.tasks)
    if assumptions_heading is not None:
        add = [f"", f"## {assumptions_heading}", ""]
        add += [f"- {x}" for x in (new_assumptions or [])] or ["- No new assumptions."]
        add += [f"- [ESCALATION] {e}" for e in (extra_escalations or [])]
        with open(factory / "ASSUMPTIONS.md", "a", encoding="utf-8") as fh:
            fh.write("\n".join(add) + "\n")
        return
    a = ["# Assumptions", ""] + ([f"- {x}" for x in s.assumptions] or ["- None."])
    if p.escalations:
        a += ["", "## Escalations raised by the planner", ""] + [f"- {e}" for e in p.escalations]
    (factory / "ASSUMPTIONS.md").write_text("\n".join(a) + "\n", encoding="utf-8")


def write_tasks(factory: Path, tasks: list[Task]) -> None:
    (factory / "TASKS.json").write_text(
        json.dumps([t.model_dump(mode="json") for t in tasks], indent=2), encoding="utf-8")


def load_tokens(factory: Path) -> list[ContractToken]:
    try:
        return [ContractToken.model_validate(x) for x in
                json.loads((factory / "CONTRACT_TOKENS.json").read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        return []



# ---- delta planning ------------------------------------------------------------------
MAX_REPLAN_TASKS = 3


class DeltaContext:
    """What delta planning needs from the run, gathered by the orchestrator."""
    def __init__(self, state: RunState, *, git_log: str, factory_tests: list[str],
                 original_tests: set[str], stacks: list[StackInfo] | None = None) -> None:
        self.state = state
        self.stacks = list(stacks or [])
        self.git_log = git_log
        self.factory_tests = sorted(factory_tests)
        self.original_tests = set(original_tests)


def next_task_id(tasks: list[Task]) -> str:
    nums = [int(m.group(1)) for t in tasks if (m := re.fullmatch(r"T-(\d+)", t.id))]
    return f"T-{(max(nums) if nums else 0) + 1:02d}"


def check_delta(out: DeltaPlanOutput, tokens: list[ContractToken], ctx: DeltaContext,
                max_tasks: int, strict: bool = True) -> list[str]:
    errors: list[str] = []
    existing = {t.id for t in ctx.state.tasks}
    n = len(out.tasks)
    if not 1 <= n <= max_tasks:
        errors.append(f"the plan has {n} new tasks; it must have between 1 and {max_tasks}")
    ids = [t.id for t in out.tasks]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        errors.append(f"duplicate task ids: {dupes}")
    reused = sorted(set(ids) & existing)
    if reused:
        errors.append(f"task ids already used by existing tasks: {reused}; use new ids")
    seen: set[str] = set()
    for t in out.tasks:
        if strict and not t.test_targets and needs_test_targets(t, ctx.stacks):
            errors.append(f"task {t.id} has no test_targets")
        if not t.target_files:
            errors.append(f"task {t.id} has no target_files")
        for d in t.depends_on:
            if d not in existing and d not in seen:
                errors.append(f"task {t.id} depends on {d}, which is neither an existing "
                              "task nor an earlier new task")
        orig = sorted(f for f in t.target_files if f in ctx.original_tests)
        if orig:
            errors.append(f"task {t.id} targets original repository tests {orig}; those are "
                          "immutable, put new tests in new files")
        seen.add(t.id)
    orig = sorted(_norm_path(f) for f in out.factory_tests_to_update
                  if _norm_path(f) in ctx.original_tests)
    if orig:
        errors.append(f"factory_tests_to_update lists original repository tests {orig}")
    missing = missing_from(tokens, "\n".join(out.contracts))
    if missing:
        errors.append("these contract tokens are missing from `contracts` (copy them "
                      f"verbatim): {missing}")
    return errors


def _parse_delta(result: AgentResult, tokens: list[ContractToken], ctx: DeltaContext,
                 origin: str, max_tasks: int) -> tuple[DeltaPlanOutput | None, list[str]]:
    obj = None
    for text in _agent_texts(result):
        obj = extract_last_json_object(text or "")
        if obj is not None:
            break
    if obj is None:
        why = "the agent timed out" if result.timed_out else (
            "the agent ran out of budget" if result.budget_exhausted else
            "no JSON object was found at the end of the answer")
        return None, [why]
    try:
        out = DeltaPlanOutput.model_validate(obj)
    except ValidationError as e:
        return None, [f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()[:20]]
    normalize(out, origin)
    return out, check_delta(out, tokens, ctx, max_tasks)


def _merge_tokens(factory: Path, new: list[ContractToken]) -> None:
    have = load_tokens(factory)
    known = {t.token for t in have}
    merged = have + [t for t in new if t.token not in known]
    (factory / "CONTRACT_TOKENS.json").write_text(
        json.dumps([t.model_dump() for t in merged], indent=2), encoding="utf-8")


def _tasks_brief(tasks: list[Task]) -> str:
    keep = ("id", "title", "status", "origin", "depends_on", "target_files", "test_targets",
            "commit_sha")
    return json.dumps([{k: getattr(t, k) for k in keep} for t in tasks], indent=1)


async def delta_plan(request: str, ctx: DeltaContext, settings: Settings, *, repo: Path,
                     origin: str, replan_task: Task | None = None,
                     emit: Callable[[Event], None] | None = None) -> Plan:
    """Plan the change for a CR (`origin` = "cr-N") or replace one failed task
    (`replan_task`). Returns only new tasks plus cancellations; the caller applies them."""
    repo = Path(repo)
    factory = repo / ".factory"
    factory.mkdir(exist_ok=True)
    st = ctx.state
    label = f"PLAN-{replan_task.id}" if replan_task else f"PLAN-{origin}"

    def log(type_: str, **data) -> None:
        if emit:
            emit(Event(type=type_, data=data))

    if replan_task is not None:
        tokens = [t for t in load_tokens(factory) if t.token in replan_task.contract_tokens] or \
            extract(replan_task.description, origin)
        max_tasks = MAX_REPLAN_TASKS
    else:
        tokens = extract(request, origin)
        _merge_tokens(factory, tokens)
        max_tasks = MAX_TASKS
    spec_path = factory / "INCEPTION_SPEC.md"
    spec_text = spec_path.read_text(encoding="utf-8") if spec_path.exists() else \
        (st.spec.model_dump_json(indent=1) if st.spec else st.feature)
    git_log = ctx.git_log if len(ctx.git_log) <= 6000 else ctx.git_log[:6000] + "\n[...]"
    schema = DeltaPlanOutput.model_json_schema()
    task_def = schema.get("$defs", {}).get("Task", {})
    for f in RUNTIME_FIELDS:
        task_def.get("properties", {}).pop(f, None)
    if "required" in task_def:
        task_def["required"] = [r for r in task_def["required"] if r not in RUNTIME_FIELDS]
    prompt = render("delta_plan.md", replan=replan_task is not None, request=request.strip(),
                    origin=origin, tokens=tokens, spec=spec_text,
                    tasks_json=_tasks_brief(st.tasks), git_log=git_log.strip(),
                    factory_tests=ctx.factory_tests, next_id=next_task_id(st.tasks),
                    untested_roots=untested_roots(ctx.stacks),
                    schema=json.dumps(schema, indent=1))

    run_kw = dict(agent="plan", tier="coding", repo=repo, task_id=label, stage="PLAN",
                  timeout_s=settings.PLAN_TIMEOUT_SEC, cr_task=origin != "initial")
    result = await opencode_runner.run_agent(prompt, **run_kw)
    out, errors = _parse_delta(result, tokens, ctx, origin, max_tasks)
    attempt = 1
    while errors and attempt <= settings.PLAN_REPAIR_ATTEMPTS:
        log("plan_rejected", errors=errors, attempt=attempt, origin=origin)
        attempt += 1
        result = await opencode_runner.run_agent(
            REPAIR.format(errors="\n".join(f"- {e}" for e in errors)),
            session_id=result.session_id, **run_kw)
        out2, errors2 = _parse_delta(result, tokens, ctx, origin, max_tasks)
        if out2 is not None or out is None:
            out, errors = out2, errors2
    if errors:
        log("plan_rejected", errors=errors, attempt=attempt, origin=origin)

    auto: list[str] = []
    if out is not None and errors:
        auto = resolve_soft(out.tasks, out.contracts, tokens, ctx.stacks, origin,
                            existing_ids={t.id for t in st.tasks})
        errors = check_delta(out, tokens, ctx, max_tasks, strict=False)
        if not errors:
            log("plan_auto_resolved", resolved=auto, origin=origin)
    if out is None or errors:
        raise PlanError(f"delta plan for {origin} invalid after {attempt - 1} repair(s)",
                        errors)

    # Only pending work can be cancelled; shipped commits stay and get changed by new tasks.
    status = {t.id: t.status for t in st.tasks}
    cancel = [c for c in dict.fromkeys(x.strip() for x in out.cancel_task_ids)
              if status.get(c) in ("PENDING", "NEEDS_REPLAN")]
    dropped = [c for c in out.cancel_task_ids if c.strip() not in cancel]
    if dropped:
        auto.append(f"Ignored cancellation of {dropped}: only pending tasks can be cancelled.")
    registered = set(ctx.factory_tests)
    update = [f for f in dict.fromkeys(_norm_path(x) for x in out.factory_tests_to_update)
              if f in registered]

    old = st.spec
    prev_assumptions = old.assumptions if old else []
    spec = Spec(feature_summary=out.feature_summary or (old.feature_summary if old else ""),
                scope_in=out.scope_in or (old.scope_in if old else []),
                scope_out=out.scope_out or (old.scope_out if old else []),
                acceptance=out.acceptance or (old.acceptance if old else []),
                contracts=out.contracts,
                standards_matrix=out.standards_matrix or (old.standards_matrix if old else []),
                assumptions=list(dict.fromkeys(prev_assumptions + out.assumptions + auto)))
    result_plan = Plan(spec=spec, tasks=list(out.tasks), cancel_task_ids=cancel,
                       factory_tests_to_update=update, escalations=out.escalations)
    log("delta_plan_ready", origin=origin, tasks=[t.id for t in out.tasks], cancel=cancel,
        factory_tests_to_update=update, replan=replan_task.id if replan_task else None)
    return result_plan
