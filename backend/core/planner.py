"""Turns the feature request into a spec and a task list with OpenCode's read-only
`plan` agent. `delta_plan` (change requests) arrives in M5."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from ..adapters.skills import CompiledStandards
from ..config import Settings
from ..models import ContractToken, Event, Plan, PlanOutput, ScoutResult, Spec, Task
from . import opencode_runner
from .contract_tokens import extract, missing_from
from .opencode_runner import AgentResult
from .prompting import render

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


def normalize(out: PlanOutput) -> PlanOutput:
    defaults = Task(id="x", title="x", description="x", target_files=[], test_targets=[])
    for t in out.tasks:
        for f in RUNTIME_FIELDS:
            setattr(t, f, getattr(defaults, f))
        t.id = t.id.strip()
        t.target_files = list(dict.fromkeys(_norm_path(p) for p in t.target_files if p.strip()))
        t.test_targets = list(dict.fromkeys(_norm_path(p) for p in t.test_targets if p.strip()))
        t.depends_on = [d.strip() for d in t.depends_on if d.strip()]
    return out


def check_plan(out: PlanOutput, tokens: list[ContractToken]) -> list[str]:
    errors: list[str] = []
    n = len(out.tasks)
    if not MIN_TASKS <= n <= MAX_TASKS:
        errors.append(f"the plan has {n} tasks; it must have between {MIN_TASKS} and {MAX_TASKS}")
    ids = [t.id for t in out.tasks]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        errors.append(f"duplicate task ids: {dupes}")
    seen: set[str] = set()
    for t in out.tasks:
        if not t.test_targets:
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


def _parse(result: AgentResult, tokens: list[ContractToken]) -> tuple[PlanOutput | None, list[str]]:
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
    return out, check_plan(out, tokens)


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
                    schema=json.dumps(plan_schema(), indent=1))

    result = await opencode_runner.run_agent(
        prompt, agent="plan", tier="coding", repo=repo, task_id="PLAN", stage="PLAN",
        timeout_s=settings.TASK_TIMEOUT_SEC)
    out, errors = _parse(result, tokens)
    if errors:
        log("plan_rejected", errors=errors, attempt=1)
        result = await opencode_runner.run_agent(
            REPAIR.format(errors="\n".join(f"- {e}" for e in errors)), agent="plan",
            tier="coding", repo=repo, task_id="PLAN", stage="PLAN",
            timeout_s=settings.TASK_TIMEOUT_SEC, session_id=result.session_id)
        out2, errors2 = _parse(result, tokens)
        if out2 is not None or out is None:
            out, errors = out2, errors2
        if errors:
            log("plan_rejected", errors=errors, attempt=2)

    auto: list[str] = []
    if out is not None and errors:
        # Missing tokens are the one defect the factory can repair itself: state them as
        # a contract verbatim so builder and gate still enforce them.
        missing = missing_from(tokens, "\n".join(out.contracts))
        others = [e for e in errors if not e.startswith("these contract tokens")]
        if missing and not others:
            out.contracts.append("Identifiers from the request, used verbatim: " +
                                 ", ".join(f"`{m}`" for m in missing))
            auto.append(f"[AUTO-RESOLVED] The plan omitted contract tokens {missing}; "
                        "they were added to the contracts verbatim.")
            errors = []
    if out is None or errors:
        raise PlanError("planner output invalid after one repair", errors)

    tasks = list(out.tasks)
    if standards.dependencies:
        dep = Task(id="T-00", title="Install standards dependencies", kind="dependency",
                   description="Add these dependencies with the repo's package manager: " +
                   ", ".join(f"{d.name}{d.spec}" for d in standards.dependencies),
                   target_files=[], test_targets=[])
        for t in tasks:
            t.depends_on = ["T-00", *t.depends_on]
        tasks.insert(0, dep)

    spec = Spec(feature_summary=out.feature_summary, scope_in=out.scope_in,
                scope_out=out.scope_out, acceptance=out.acceptance, contracts=out.contracts,
                standards_matrix=out.standards_matrix, assumptions=out.assumptions + auto)
    result_plan = Plan(spec=spec, tasks=tasks, escalations=out.escalations)
    write_artifacts(factory, result_plan, tokens)
    log("plan_ready", tasks=[t.id for t in tasks], contracts=len(spec.contracts))
    return result_plan


def write_artifacts(factory: Path, p: Plan, tokens: list[ContractToken]) -> None:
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

