"""QA: independent tests written from the spec only, kept only when they pass.

A fresh OpenCode session sees INCEPTION_SPEC.md, the contract tokens, the test-conventions
section of REPO_MAP.md and the list of changed files: no builder history. Its tests go into
new `test_forgeline_<slug>` (Python) or `<slug>.forgeline.test.<ext>` (JS) files. Failing
tests get one triage (a test that contradicts the spec is fixed by QA, otherwise the builder
gets one fix task); whatever still fails is deleted and logged. The remaining set goes through
the verifier and is committed and pushed only if it is green."""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any, Callable

from ..adapters.skills import CompiledStandards
from ..config import Settings
from ..models import Event, QAReport, RunState, ScoutResult, StackInfo, Task, TestRun
from . import builder, opencode_runner
from .deadline import DeadlineGovernor
from .git_manager import GitManager, PushFailed, is_test_file
from .planner import extract_last_json_object, load_tokens
from .prompting import render
from .test_results import is_under, merge_runs, run_tests, test_file_of
from .verifier import _stack_for, verify

QA_MARKERS = ("test_forgeline_", ".forgeline.test.")
MAX_FILES = 6


def is_qa_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith("test_forgeline_") or ".forgeline.test." in name


def slugify(text: str, sep: str = "_", limit: int = 32) -> str:
    s = re.sub(r"[^a-z0-9]+", sep, text.lower()).strip(sep)
    return (s[:limit].strip(sep)) or "feature"


def conventions_section(repo: Path) -> str:
    try:
        text = (repo / ".factory" / "REPO_MAP.md").read_text(encoding="utf-8")
    except OSError:
        return "(no repository map; follow the style of the existing tests)"
    m = re.search(r"^## Test conventions\s*$(.*?)(?=^## |\Z)", text, re.DOTALL | re.MULTILINE)
    return m.group(1).strip() if m else "(see the existing tests)"


def qa_file_for(stack: StackInfo, slug: str, round_no: int, repo: Path) -> str:
    dirs = [d for d in stack.test_dirs if is_under(d, stack.root)]
    base = dirs[0] if dirs else (f"{stack.root.rstrip('/')}/tests" if stack.root not in ("", ".")
                                 else "tests")
    suffix = f"_r{round_no}" if round_no > 1 else ""
    if stack.language == "python":
        return f"{base}/test_forgeline_{slug}{suffix}.py"
    root = repo / (stack.root if stack.root not in ("", ".") else "")
    ext = "ts" if (root / "tsconfig.json").exists() else "js"
    return f"{base}/{slug.replace('_', '-')}{suffix.replace('_', '-')}.forgeline.test.{ext}"


# ---- removing individual failing tests ----------------------------------------------------
def _py_drop(src: str, names: set[str]) -> str | None:
    """Source without the named test functions; None if nothing is left to run."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return None
    lines = src.splitlines(keepends=True)
    spans: list[tuple[int, int]] = []

    def visit(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
                start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                spans.append((start, node.end_lineno or node.lineno))
            elif isinstance(node, ast.ClassDef):
                before = len(spans)
                visit(node.body)
                methods = [n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
                if len(spans) > before and all(
                        any(s <= m.lineno <= e for s, e in spans[before:]) for m in methods):
                    del spans[before:]
                    start = min([node.lineno] + [d.lineno for d in node.decorator_list])
                    spans.append((start, node.end_lineno or node.lineno))

    visit(tree.body)
    for s, e in sorted(spans, reverse=True):
        del lines[s - 1:e]
    out = "".join(lines)
    try:
        left = ast.parse(out)
    except SyntaxError:
        return None
    has_test = any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")
                   for n in ast.walk(left))
    return out if has_test else None


_JS_CALL = re.compile(r"""\b(?:it|test)(?:\.(?:only|skip|concurrent|each\([^)]*\)))?\s*\(\s*(['"`])((?:\\.|(?!\1).)*)\1""")


def _js_span(src: str, open_paren: int) -> int:
    """Index just past the `)` matching the one at `open_paren` (string and comment aware)."""
    depth, i, quote = 0, open_paren, ""
    while i < len(src):
        c = src[i]
        if quote:
            if c == "\\":
                i += 1
            elif c == quote:
                quote = ""
        elif c in "'\"`":
            quote = c
        elif src.startswith("//", i):
            i = src.find("\n", i)
            if i < 0:
                return len(src)
        elif src.startswith("/*", i):
            j = src.find("*/", i)
            i = len(src) if j < 0 else j + 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return len(src)


def _js_drop(src: str, names: set[str]) -> str | None:
    cuts: list[tuple[int, int]] = []
    for m in _JS_CALL.finditer(src):
        title = m.group(2)
        if any(n == title or n.endswith(" " + title) for n in names):
            end = _js_span(src, src.index("(", m.start()))
            while end < len(src) and src[end] in " \t;":
                end += 1
            cuts.append((m.start(), end))
    if not cuts:
        return None
    for s, e in sorted(cuts, reverse=True):
        src = src[:s] + src[e:]
    return src if _JS_CALL.search(src) else None


def drop_tests(path: Path, names: list[str]) -> bool:
    """Remove the named tests from a QA file. Deletes the file when none are left or when it
    cannot be edited safely. True if the file was deleted."""
    try:
        src = path.read_text(encoding="utf-8")
    except OSError:
        return True
    if path.suffix == ".py":
        base = {re.sub(r"\[.*\]$", "", n.split("::")[-1]) for n in names}
        new = _py_drop(src, base)
    else:
        new = _js_drop(src, {n.split("::")[-1] for n in names})
    if new is None:
        path.unlink(missing_ok=True)
        return True
    path.write_text(new, encoding="utf-8")
    return False


# ---- running the new tests ---------------------------------------------------------------
class _Outcome:
    def __init__(self) -> None:
        self.passed: set[str] = set()
        self.failing: dict[str, list[Any]] = {}      # file -> failing TestResults
        self.broken: dict[str, str] = {}             # file -> why the whole file is unusable
        self.excerpt = ""


async def _run_qa_tests(files_by_stack: dict[str, list[str]], scout: ScoutResult,
                        repo: Path, settings: Settings) -> _Outcome:
    out = _Outcome()
    lines: list[str] = []
    for st in scout.stacks:
        files = [f for f in files_by_stack.get(st.root, []) if (repo / f).exists()]
        if not files or not st.test_cmd:
            continue
        run: TestRun = await run_tests(st, targets=files, timeout_s=settings.TEST_TIMEOUT_SEC,
                                       repo=repo)
        out.passed |= {r.id for r in run.results if r.outcome == "passed"}
        explained: set[str] = set()
        for r in run.results:
            if r.outcome in ("failed", "error"):
                f = r.file or test_file_of(r.id)
                f = f if f in files else next((x for x in files if x.endswith(f)), files[0])
                out.failing.setdefault(f, []).append(r)
                explained.add(f)
                lines.append(f"FAILED {r.id}\n" + "\n".join(r.message.splitlines()[:12]))
        seen = {r.file for r in run.results if r.file}
        if run.timed_out or run.exit_code is None:
            for f in files:
                out.broken[f] = "test run timed out or could not start"
        elif run.exit_code != 0 and not any(r.outcome in ("failed", "error") for r in run.results):
            for f in files:
                out.broken[f] = f"test command exited {run.exit_code} without a per-test failure"
            lines.append(run.output_tail[-1500:])
        elif run.exit_code == 0 and not run.results and not run.coarse:
            for f in files:
                out.broken[f] = "no tests were collected"
        elif run.exit_code == 0:
            for f in files:
                if f not in seen and not run.coarse:
                    out.broken[f] = "no tests were collected from this file"
    out.excerpt = "\n\n".join(lines)[-6000:]
    return out


async def _snapshot_source(git: GitManager, head0: str, qa_files: set[str]) -> dict[str, bytes]:
    """Contents of the non-QA files changed since `head0`, so a fix round can be undone
    without touching earlier rounds or the QA tests."""
    snap: dict[str, bytes] = {}
    for f in await git.changed_files(head0):
        if f in qa_files:
            continue
        try:
            snap[f] = (git.repo / f).read_bytes()
        except OSError:
            pass
    return snap


async def _restore_source(git: GitManager, head0: str, qa_files: set[str],
                          snap: dict[str, bytes]) -> None:
    """Put every non-QA file back as it was in `snap` (or at `head0` when not in it)."""
    for f in await git.changed_files(head0):
        if f in qa_files:
            continue
        if f in snap:
            (git.repo / f).write_bytes(snap[f])
        else:
            await git.discard([f])
    for f, data in snap.items():
        if not (git.repo / f).exists():
            (git.repo / f).parent.mkdir(parents=True, exist_ok=True)
            (git.repo / f).write_bytes(data)


def _failing_ids(o: _Outcome) -> list[str]:
    return [r.id for rs in o.failing.values() for r in rs]


# ---- the QA stage --------------------------------------------------------------------------
async def run_qa(state: RunState, *, git: GitManager, settings: Settings, scout: ScoutResult,
                 governor: DeadlineGovernor | None = None,
                 standards: CompiledStandards | None = None,
                 emit: Callable[[Event], None] | None = None) -> QAReport:
    repo = git.repo
    factory = repo / ".factory"
    round_no = state.qa_rounds + 1
    report = QAReport(round=round_no)

    def log(type_: str, **data: Any) -> None:
        if emit:
            emit(Event(type=type_, data=data))

    def write_report() -> QAReport:
        (factory / "QA_REPORT.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
        log("qa_report", **json.loads(report.model_dump_json()))
        return report

    def may(kind: str) -> bool:
        return governor is None or governor.may_start(kind)  # type: ignore[arg-type]

    head0 = await git.head()
    await git.reset_hard(head0)          # HEAD is always green; drop any leftover work
    base = state.base_commit_sha or head0
    changed = [f for f in await git.changed_files(base)]
    source = [f for f in changed if not is_test_file(f) and not git.is_original_test(f)]
    stacks: dict[str, StackInfo] = {}
    for f in source:
        st = _stack_for(f, scout.stacks)
        if st is not None and st.test_cmd:
            stacks[st.root] = st
    if not stacks:
        report.skipped_reason = "no changed source files in a stack with a runnable test command"
        state.qa_rounds, state.qa_head = round_no, head0
        return write_report()

    spec_path = factory / "INCEPTION_SPEC.md"
    spec = spec_path.read_text(encoding="utf-8") if spec_path.exists() else state.feature
    tokens = [t.token for t in load_tokens(factory)]
    slug = slugify(state.spec.feature_summary if state.spec else state.feature)
    existing_all = sorted(f for f in git.factory_tests if is_qa_file(f))
    files_by_stack: dict[str, list[str]] = {}
    existing: list[str] = []
    for root, st in list(stacks.items())[:MAX_FILES]:
        mine = [f for f in existing_all if is_under(f, st.root) and (repo / f).exists()]
        existing += mine
        files_by_stack[root] = mine + [qa_file_for(st, slug, round_no, repo)]
    allowed = [f for fs in files_by_stack.values() for f in fs]
    qa_files = set(allowed)
    auth_rules = [r.text for r in (standards.rules if standards else []) if r.area == "auth"]
    auth_rules += [c.message or c.pattern for c in (standards.checks if standards else [])
                   if c.area == "auth"]
    prompt = render("qa_author.md", spec=spec[:14000], tokens=tokens, auth_rules=auth_rules[:8],
                    conventions=conventions_section(repo), changed=source[:60], files=allowed,
                    existing=existing)
    log("qa_started", round=round_no, files=allowed)

    async def enforce_scope() -> None:
        stray = [f for f in await git.changed_files(head0) if f not in qa_files]
        if stray:
            await git.discard(stray)
            report.notes.append(f"reverted files QA must not touch: {stray}")

    agent = await opencode_runner.run_agent(
        prompt, agent="build", tier="coding", repo=repo, task_id="QA", stage="QA",
        timeout_s=settings.TASK_TIMEOUT_SEC)
    await enforce_scope()
    written = [f for f in allowed if (repo / f).exists() and f in set(await git.changed_files(head0))]
    if not written:
        why = "timed out" if agent.timed_out else "ran out of budget" if agent.budget_exhausted \
            else "wrote no test files"
        report.skipped_reason = f"the QA agent {why}"
        await git.reset_hard(head0)
        state.qa_rounds, state.qa_head = round_no, head0
        return write_report()
    report.files = written
    by_stack = {r: [f for f in fs if f in written] for r, fs in files_by_stack.items()}

    outcome = await _run_qa_tests(by_stack, scout, repo, settings)
    report.tests_written = len(outcome.passed) + len(_failing_ids(outcome))

    # ---- triage once, then bounded builder fix rounds ---------------------------------------
    test_wrong: set[str] = set()
    if (outcome.failing or outcome.broken) and may("qa_extra"):
        verdict = await opencode_runner.run_agent(
            render("qa_triage.md", failures=outcome.excerpt or "(see the test files)"),
            agent="build", tier="coding", repo=repo, task_id="QA", stage="QA",
            timeout_s=settings.TASK_TIMEOUT_SEC, optional=True, session_id=agent.session_id)
        await enforce_scope()
        triage = extract_last_json_object(verdict.final_text or "") or {}
        test_wrong = set(map(str, triage.get("test_wrong") or []))
        report.triage = f"test_wrong={sorted(test_wrong)}; code_wrong={triage.get('code_wrong', [])}"
        outcome = await _run_qa_tests(by_stack, scout, repo, settings)
        rounds = (governor.max_fix_retries(settings.QA_FIX_ROUNDS) if governor is not None
                  else settings.QA_FIX_ROUNDS)
        fix_session: str | None = None
        n_round = 0
        while n_round < rounds and not outcome.broken and may("qa_extra"):
            code_side = [r for rs in outcome.failing.values() for r in rs if r.id not in test_wrong]
            if not code_side:
                break
            n_round += 1
            snapshot = await _snapshot_source(git, head0, qa_files)
            fix = Task(id=f"QA-FIX-{n_round}", title="Fix defects found by the independent QA tests",
                       description="Independent tests written from the spec fail against the "
                                   "implementation. Fix the implementation, not the tests.",
                       target_files=sorted(set(source)), test_targets=sorted(written),
                       contract_tokens=tokens[:20], base_sha=head0,
                       origin="cr-qa" if state.change_requests else "initial")
            bo = await builder.build_task(fix, state, git=git, settings=settings,
                                          fix_context=outcome.excerpt, standards=standards,
                                          test_hint=", ".join(written), session_id=fix_session)
            fix_session = bo.agent.session_id or fix_session
            stray_src = [f for f in await git.changed_files(head0)
                         if f not in qa_files and (git.is_original_test(f) or is_test_file(f))]
            if stray_src:
                await git.discard(stray_src)
            after = await _run_qa_tests(by_stack, scout, repo, settings)
            left = [r for rs in after.failing.values() for r in rs if r.id not in test_wrong]
            safe = False
            if not after.broken and len(left) < len(code_side):
                check = await verify(fix, scout, git, full=scout.test_strategy == "full",
                                     since=head0, settings=settings)
                safe = (not check.regressions and not check.touched_original_tests
                        and check.typecheck_ok and check.build_ok)
            log("qa_fix_round", round=n_round, failing_before=len(code_side),
                failing_after=len(left), kept=safe)
            if not safe:
                await _restore_source(git, head0, qa_files, snapshot)
                report.notes.append(f"QA fix round {n_round} did not help or broke something; "
                                    "rolled back")
                outcome = await _run_qa_tests(by_stack, scout, repo, settings)
                break
            report.builder_fix = "applied"
            outcome = after
    elif outcome.failing or outcome.broken:
        report.triage = "no time for triage; failing tests dropped"

    # ---- drop what still fails ------------------------------------------------------------
    for f, rs in outcome.failing.items():
        deleted = drop_tests(repo / f, [r.name for r in rs])
        for r in rs:
            report.tests_dropped.append({"id": r.id, "reason": "still failing after triage"})
            if r.id not in test_wrong:
                gap = {"id": r.id, "reason": (r.message.splitlines() or ["failing"])[0][:200]}
                report.known_gaps.append(gap)
                if gap["id"] not in {g["id"] for g in state.known_gaps}:
                    state.known_gaps.append(gap)
        log("qa_test_dropped", file=f, tests=[r.id for r in rs], file_deleted=deleted)
    if report.known_gaps:
        log("qa_known_gaps", gaps=report.known_gaps)
    for f, why in outcome.broken.items():
        if (repo / f).exists():
            (repo / f).unlink()
        report.tests_dropped.append({"id": f, "reason": why})
        log("qa_test_dropped", file=f, tests=[], file_deleted=True, reason=why)

    surviving = [f for f in written if (repo / f).exists()]
    if not surviving:
        report.skipped_reason = "every QA test was dropped"
        report.builder_fix = "rolled_back" if report.builder_fix == "applied" else report.builder_fix
        await git.reset_hard(head0)
        state.qa_rounds, state.qa_head = round_no, head0
        return write_report()

    # ---- verify the whole set, commit and push only if green ------------------------------
    final = await _run_qa_tests({r: [f for f in fs if f in surviving] for r, fs in by_stack.items()},
                                scout, repo, settings)
    probe = Task(id="QA", title="QA tests", description="independent QA tests", kind="test",
                 target_files=[], test_targets=surviving)
    verdict_v = await verify(probe, scout, git, full=scout.test_strategy == "full",
                             since=head0, settings=settings)
    state.tests_current_passed = verdict_v.run.n_passed
    state.tests_current_failed = verdict_v.run.n_failed
    state.tests_regressions = len(verdict_v.regressions)
    if (final.failing or final.broken or not verdict_v.passed) and report.builder_fix == "applied":
        # Keep the tests that pass without the fix rather than losing them all.
        await _restore_source(git, head0, qa_files, {})
        report.builder_fix = "rolled_back"
        report.notes.append("the final verification failed with the builder fix; retried "
                            "with the fix rolled back")
        final = await _run_qa_tests({r: [f for f in fs if f in surviving]
                                     for r, fs in by_stack.items()}, scout, repo, settings)
        for f, rs in final.failing.items():
            drop_tests(repo / f, [r.name for r in rs])
            for r in rs:
                gap = {"id": r.id, "reason": "fails without the rolled-back fix"}
                report.tests_dropped.append(gap)
                report.known_gaps.append(gap)
                state.known_gaps.append(gap)
        surviving = [f for f in surviving if (repo / f).exists()]
        if surviving:
            final = await _run_qa_tests({r: [f for f in fs if f in surviving]
                                         for r, fs in by_stack.items()}, scout, repo, settings)
            verdict_v = await verify(probe.model_copy(update={"test_targets": surviving}), scout,
                                     git, full=scout.test_strategy == "full", since=head0,
                                     settings=settings)
            state.tests_current_passed = verdict_v.run.n_passed
            state.tests_current_failed = verdict_v.run.n_failed
            state.tests_regressions = len(verdict_v.regressions)
    if not surviving or final.failing or final.broken or not verdict_v.passed:
        why = verdict_v.reasons or ["QA tests failed on the final run"]
        report.notes.append(f"final verification failed: {why}")
        for f in surviving:
            report.tests_dropped.append({"id": f, "reason": f"final verification failed: {why}"})
        report.builder_fix = "rolled_back" if report.builder_fix == "applied" else report.builder_fix
        await git.reset_hard(head0)
        report.files = []
        state.qa_rounds, state.qa_head = round_no, head0
        return write_report()

    report.tests_kept = sorted(final.passed)
    # The fix and the tests land as separate commits, fix first, so each is green on its own
    # (the fix passed the original suite without the new tests) and either can be reverted.
    fix_files = [f for f in await git.changed_files(head0) if f not in qa_files]
    if report.builder_fix == "applied" and fix_files:
        fsha = await git.commit("fix(QA-FIX): fix defects found by the independent QA tests",
                                paths=fix_files)
        report.fix_commit_sha = fsha
        state.commits.append(fsha)
    sha = await git.commit(f"test(factory): independent QA tests for {slug.replace('_', ' ')}")
    for f in surviving:
        try:
            git.register_factory_test(f)
        except ValueError:
            pass
    report.committed_sha = sha
    report.files = surviving
    if report.builder_fix == "applied":
        report.builder_fix = "shipped"
    state.commits.append(sha)
    state.qa_tests_added += len(report.tests_kept)
    try:
        await git.push()
        report.pushed = git.auto_push
        if git.auto_push:
            state.last_pushed_sha = sha
    except PushFailed as e:
        report.notes.append(f"push failed: {e}")
    state.qa_rounds, state.qa_head = round_no, sha
    return write_report()
