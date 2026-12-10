"""Executes one task: render the prompt, run the build agent, check the diff."""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict

from ..adapters.skills import CompiledStandards, rules_for
from ..config import Settings
from ..models import RunState, Task
from . import opencode_runner
from .git_manager import GitManager
from .opencode_runner import AgentResult
from .prompting import render
from .test_results import test_file_of

LOCKFILES = {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
             "bun.lockb", "poetry.lock", "uv.lock", "Pipfile.lock", "pdm.lock",
             "Cargo.lock", "go.sum", "Gemfile.lock", "composer.lock"}
MANIFESTS = {"package.json", "pyproject.toml", "setup.py", "setup.cfg", "Pipfile",
             "Cargo.toml", "go.mod", "Gemfile", "composer.json"}

# Build and test by-products the agent may leave behind. They are excluded locally
# (.git/info/exclude, never .gitignore) so they neither trip the diff guard nor get committed.
JUNK_PATTERNS = ["__pycache__/", "*.pyc", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/",
                 ".coverage", ".coverage.*", "htmlcov/", "*.egg-info/", ".tox/", ".nox/",
                 "node_modules/", ".vite/", ".vitest/", "coverage/", ".nyc_output/",
                 ".eslintcache", ".DS_Store", "Thumbs.db"]

TASK_FIELDS = ("id", "title", "description", "kind", "depends_on", "target_files",
               "test_targets", "contract_tokens", "acceptance_ref", "standards_rules")


class BuildOutcome(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    agent: AgentResult
    diff_ok: bool
    diff_violations: list[str]
    changed_files: list[str]


def ensure_junk_excluded(repo: Path) -> None:
    ex = Path(repo) / ".git" / "info" / "exclude"
    ex.parent.mkdir(parents=True, exist_ok=True)
    text = ex.read_text(encoding="utf-8") if ex.exists() else ""
    have = set(text.splitlines())
    add = [p for p in JUNK_PATTERNS if p not in have]
    if add:
        if text and not text.endswith("\n"):
            text += "\n"
        ex.write_text(text + "# ForgeLine: build and test by-products\n" + "\n".join(add) + "\n",
                      encoding="utf-8")


def _is_manifest(path: str) -> bool:
    name = PurePosixPath(path).name
    return name in MANIFESTS or (name.startswith("requirements") and name.endswith((".txt", ".in")))


async def diff_guard(task: Task, git: GitManager, since: str,
                     tolerance: int) -> tuple[list[str], list[str]]:
    """Returns (violations, changed_files) for the change since `since`."""
    changed = await git.changed_files(since)
    violations: list[str] = []
    if not changed:
        return ["no files changed"], changed
    touched = sorted({f for f in changed if git.is_original_test(f)} |
                     set(await git.touched_original_tests()))
    if touched:
        violations.append(f"original test files modified or deleted: {touched}")
    if task.kind != "dependency":
        locks = [f for f in changed if PurePosixPath(f).name in LOCKFILES]
        manifests = [f for f in changed if _is_manifest(f) and f not in task.target_files]
        if locks or manifests:
            violations.append("lockfile or dependency manifest changed in a non-dependency "
                              f"task: {locks + manifests}")
    allowed = set(task.target_files) | {test_file_of(t) for t in task.test_targets}
    outside = [f for f in changed if f not in allowed and not git.is_factory_test(f)]
    if len(outside) > tolerance:
        violations.append(f"{len(outside)} files changed outside target_files (tolerance "
                          f"{tolerance}): {outside[:15]}")
    gh = [f for f in changed if f.startswith(".github/")]
    if gh:
        violations.append(f"files under .github/ changed: {gh}")
    return violations, changed


def render_prompt(task: Task, state: RunState, *, settings: Settings,
                  standards: CompiledStandards | None = None, fix_context: str | None = None,
                  violations: list[str] | None = None, factory_tests: list[str] | None = None,
                  test_hint: str = "") -> str:
    spec = state.spec
    summary = spec.feature_summary if spec else state.feature.strip()
    goal = "\n".join([
        f"Feature: {' '.join(summary.split())[:400]}",
        f"This step: {task.id} {task.title}.",
        "Leave the whole test suite green when you finish.",
    ])
    refs = set(task.acceptance_ref)
    criteria = [ac for ac in (spec.acceptance if spec else []) if not refs or ac.id in refs]
    contracts = [c for c in (spec.contracts if spec else [])
                 if not task.contract_tokens or any(t in c for t in task.contract_tokens)]
    rules = []
    if standards:
        rules = [r for r in rules_for(task.target_files, standards)
                 if not task.standards_rules or r.id in task.standards_rules]
    done = [f"{t.id} {t.title} ({', '.join(t.target_files)})" for t in state.tasks
            if t.status == "DONE"]
    cr = next((c for c in state.change_requests if c.id == task.origin), None)
    ctx = dict(goal=goal,
               task_json=json.dumps({k: getattr(task, k) for k in TASK_FIELDS}, indent=2),
               criteria=criteria, contracts=contracts, tokens=task.contract_tokens, rules=rules,
               done=done, factory_tests=sorted(factory_tests or []),
               change_request=(cr.text.strip() if cr else ""), cr_id=(cr.id if cr else ""),
               tolerance=settings.DIFF_TOLERANCE_FILES,
               test_hint=test_hint or f"tests: {', '.join(task.test_targets)}")
    if fix_context is None:
        return render("build_task.md", **ctx)
    return render("fix_task.md", error_excerpt=fix_context.strip() or "(no output)",
                  violations=violations or [], **ctx)


async def build_task(task: Task, state: RunState, *, git: GitManager, settings: Settings,
                     fix_context: str | None = None, violations: list[str] | None = None,
                     session_id: str | None = None, standards: CompiledStandards | None = None,
                     test_hint: str = "") -> BuildOutcome:
    prompt = render_prompt(task, state, settings=settings, standards=standards,
                           fix_context=fix_context, violations=violations,
                           factory_tests=sorted(git.factory_tests), test_hint=test_hint)
    stage = "BUILD" if fix_context is None else "FIX"
    agent = await opencode_runner.run_agent(
        prompt, agent="build", tier="coding", repo=git.repo, task_id=task.id, stage=stage,
        timeout_s=settings.TASK_TIMEOUT_SEC, session_id=session_id,
        cr_task=task.origin != "initial")
    since = task.base_sha or git.base_commit_sha or await git.head()
    viols, changed = await diff_guard(task, git, since, settings.DIFF_TOLERANCE_FILES)
    return BuildOutcome(agent=agent, diff_ok=not viols, diff_violations=viols,
                        changed_files=changed)
