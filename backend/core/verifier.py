"""Run checks after a change and judge them against the baseline.

Pass/fail comes only from exit codes and parsed per-test results (invariant 2)."""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel

from ..config import Settings, get_settings
from ..models import ScoutResult, StackInfo, Task, TestRun
from .git_manager import GitManager, is_test_file
from .test_results import (is_under, merge_runs, run_process, run_tests, summary_line,
                           test_file_of)

PY_EXT = (".py",)
JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")


class Verdict(BaseModel):
    passed: bool
    regressions: list[str] = []
    new_failures: list[str] = []
    touched_original_tests: list[str] = []
    lint_ok: bool = True
    typecheck_ok: bool = True
    build_ok: bool = True
    error_excerpt: str = ""
    run: TestRun
    flaky: list[str] = []
    reasons: list[str] = []


def _stack_for(path: str, stacks: list[StackInfo]) -> StackInfo | None:
    """The deepest stack containing `path` whose language can run it."""
    def score(st: StackInfo) -> tuple[int, int]:
        ext_ok = path.endswith(PY_EXT) if st.language == "python" else path.endswith(JS_EXT)
        return (1 if ext_ok else 0, len(st.root.strip(".")))
    candidates = [st for st in stacks if is_under(path, st.root)]
    if not candidates:
        return None
    best = max(candidates, key=score)
    return best if score(best)[0] == 1 else None


def plan_targets(task: Task | None, changed: list[str], scout: ScoutResult,
                 repo: Path) -> dict[str, list[str]]:
    """Map stack root -> test targets (files or node IDs) for a targeted run."""
    wanted: list[str] = []
    if task:
        wanted += task.test_targets
    wanted += [f for f in changed if is_test_file(f) and (repo / f).is_file()]
    by_stack: dict[str, list[str]] = {}
    for t in dict.fromkeys(wanted):
        f = test_file_of(t)
        if not (repo / f).exists():
            continue  # reported separately as a missing promised target
        if (repo / f).is_file() and not is_test_file(f):
            continue  # fixtures and data under tests/ are not collectable test files
        st = _stack_for(f, scout.stacks)
        if st is None or not st.test_cmd:
            continue
        by_stack.setdefault(st.root, []).append(t)
    return by_stack


def _assess_run(run: TestRun, st: StackInfo, targets: list[str] | None,
                scout: ScoutResult) -> list[str]:
    """Problems with one stack's run that per-test results alone do not show."""
    if run.exit_code is None and not run.timed_out:
        return [f"[{st.root}] test command could not start"]
    if run.timed_out:
        return [f"[{st.root}] test run timed out"]
    if run.exit_code == 0:
        return []
    base = scout.baseline_runs.get(st.root)
    if run.coarse:
        # Counts are only comparable for a full run against a full, equally coarse baseline.
        if targets is None and base is not None and base.coarse and \
                base.exit_code == run.exit_code and "passed" in run.summary_counts and \
                "passed" in base.summary_counts:
            more_failed = (run.summary_counts.get("failed", 0) + run.summary_counts.get("error", 0)
                           > base.summary_counts.get("failed", 0) + base.summary_counts.get("error", 0))
            fewer_passed = run.summary_counts["passed"] < base.summary_counts["passed"]
            if not more_failed and not fewer_passed:
                return []
        return [f"[{st.root}] test command exited {run.exit_code} and no per-test output "
                f"was available to show the failures are pre-existing"]
    if st.test_runner == "pytest" and run.exit_code == 5:
        if targets:
            return [f"[{st.root}] no tests were collected from the task's test targets"]
        if base is not None and base.exit_code == 5:
            return []
        return [f"[{st.root}] no tests were collected"]
    if st.test_runner == "pytest" and run.exit_code != 1:
        return [f"[{st.root}] pytest exited {run.exit_code} (interrupted, internal or usage "
                f"error), not a plain test failure"]
    if not run.failed_ids:
        return [f"[{st.root}] test command exited {run.exit_code} without reporting a failing test"]
    return []


def _vanished(run: TestRun, st: StackInfo, targets: list[str] | None,
              scout: ScoutResult) -> list[str]:
    """Baseline-passing tests in this run's scope that are now missing or skipped."""
    if run.coarse or run.timed_out:
        return []
    file_targets = {t for t in targets or [] if "::" not in t}
    node_targets = {t for t in targets or [] if "::" in t}
    scope = {t for t in scout.baseline.passed_ids
             if is_under(test_file_of(t), st.root)
             and (targets is None or test_file_of(t) in file_targets or t in node_targets)}
    present = {r.id for r in run.results if r.outcome != "skipped"}
    return sorted(scope - present)


async def verify(task: Task | None, scout: ScoutResult, git: GitManager, *, full: bool,
                 since: str | None = None, settings: Settings | None = None) -> Verdict:
    s = settings or get_settings()
    repo = git.repo
    since = since or (task.base_sha if task and task.base_sha else git.base_commit_sha)
    if since is None:
        since = await git.head()
    changed = await git.changed_files(since)
    touched = sorted({f for f in changed if git.is_original_test(f)} |
                     set(await git.touched_original_tests()))
    reasons: list[str] = []
    if touched:
        reasons.append(f"original test files changed or removed: {touched}")

    missing_targets = [t for t in (task.test_targets if task else [])
                       if not (repo / test_file_of(t)).exists()]

    runnable = [st for st in scout.stacks if st.test_cmd]
    targeted = {} if full else plan_targets(task, changed, scout, repo)
    selected: dict[str, list[str] | None] = (
        dict(targeted) if targeted else {st.root: None for st in runnable})
    if not runnable:
        reasons.append("no runnable test command; only static checks were applied")

    async def run_selected(sel: dict[str, list[str] | None]) -> dict[str, TestRun]:
        out: dict[str, TestRun] = {}
        for st in runnable:
            if st.root in sel:
                out[st.root] = await run_tests(st, targets=sel[st.root],
                                               timeout_s=s.TEST_TIMEOUT_SEC, repo=repo)
        return out

    def evaluate(runs: dict[str, TestRun]) -> tuple[list[str], list[str], list[str], list[str]]:
        problems: list[str] = []
        vanished: list[str] = []
        for st in runnable:
            if st.root in runs:
                problems += _assess_run(runs[st.root], st, selected[st.root], scout)
                vanished += _vanished(runs[st.root], st, selected[st.root], scout)
        merged = merge_runs(list(runs.values())) if runs else TestRun(exit_code=0)
        ignore = scout.known_failing | scout.env_blocked
        failing = merged.failed_ids - ignore
        regressions = sorted({t for t in failing if t in scout.baseline.passed_ids} |
                             set(vanished))
        new_failures = sorted(t for t in failing if t not in scout.baseline.passed_ids)
        return problems, regressions, new_failures, vanished

    runs = await run_selected(selected)
    problems, regressions, new_failures, vanished = evaluate(runs)

    # Flakiness check: re-run the *same* selection once (same files, same order), so an
    # order-dependent failure the change caused reproduces. Only if the whole re-run is
    # clean is the first failure treated as flaky.
    flaky: list[str] = []
    if regressions and not problems and not new_failures and not vanished:
        rerun = await run_selected(selected)
        p2, r2, n2, v2 = evaluate(rerun)
        if not p2 and not r2 and not n2 and not v2:
            flaky = regressions
            runs, regressions = rerun, []

    run = merge_runs(list(runs.values())) if runs else TestRun(exit_code=0)
    if missing_targets:
        new_failures += [f"{t} (test target not created)" for t in missing_targets]

    lint_ok, _ = await _lint(changed, scout, repo, s)
    typecheck_ok, tc_out = await _typecheck(changed, scout, repo, s)
    build_ok, build_out = await _build(changed, scout, repo, s)
    reasons += problems
    if not typecheck_ok:
        reasons.append("typecheck failed")
    if not build_ok:
        reasons.append("build failed")
    if vanished:
        reasons.append(f"baseline-passing tests missing or skipped: {vanished[:10]}")
    if regressions:
        reasons.append(f"regressions: {regressions[:10]}")
    if new_failures:
        reasons.append(f"failing tests: {new_failures[:10]}")
    if flaky:
        reasons.append(f"flaky on first run, clean on identical re-run: {flaky[:10]}")

    passed = (not regressions and not new_failures and not touched and typecheck_ok
              and build_ok and not problems)
    excerpt = "" if passed else _excerpt(run, regressions + new_failures, reasons, tc_out,
                                         s.ERROR_EXCERPT_MAX_LINES, build_out)
    return Verdict(passed=passed, regressions=regressions, new_failures=new_failures,
                   touched_original_tests=touched, lint_ok=lint_ok, typecheck_ok=typecheck_ok,
                   build_ok=build_ok,
                   error_excerpt=excerpt, run=run, flaky=flaky, reasons=reasons)


async def _lint(changed: list[str], scout: ScoutResult, repo: Path, s: Settings) -> tuple[bool, str]:
    ok, outs = True, []
    for st in scout.stacks:
        if not st.lint_cmd:
            continue
        ext = PY_EXT if st.language == "python" else JS_EXT
        files = [_rel_to(f, st.root) for f in changed
                 if is_under(f, st.root) and f.endswith(ext) and (repo / f).is_file()]
        if not files:
            continue
        code, out, timed_out, _ = await run_process([*st.lint_cmd, *files], repo / st.root, 120)
        if code != 0 or timed_out:
            ok = False
            outs.append(out[-3000:])
    return ok, "\n".join(outs)


async def _typecheck(changed: list[str], scout: ScoutResult, repo: Path,
                     s: Settings) -> tuple[bool, str]:
    ok, outs = True, []
    for st in scout.stacks:
        if not st.typecheck_cmd:
            continue
        ext = PY_EXT if st.language == "python" else JS_EXT
        files = [_rel_to(f, st.root) for f in changed
                 if is_under(f, st.root) and f.endswith(ext) and (repo / f).is_file()]
        if not files:
            continue
        cmd = [*st.typecheck_cmd, *files] if st.typecheck_takes_files else st.typecheck_cmd
        code, out, timed_out, _ = await run_process(cmd, repo / st.root, s.TEST_TIMEOUT_SEC)
        if code != 0 or timed_out:
            ok = False
            outs.append(out[-4000:])
    return ok, "\n".join(outs)


BUILD_INPUT_EXT = JS_EXT + (".css", ".scss", ".sass", ".less", ".html", ".json", ".vue",
                             ".svelte", ".svg")


async def _build(changed: list[str], scout: ScoutResult, repo: Path,
                 s: Settings) -> tuple[bool, str]:
    """Run each stack's build when files under it changed. Only stacks whose build was green
    at baseline carry a `build_cmd` (scout drops the rest). Whatever the build writes is put
    back afterwards so it can never be committed."""
    ok, outs = True, []
    for st in scout.stacks:
        if not st.build_cmd:
            continue
        if not any(is_under(f, st.root) and f.endswith(BUILD_INPUT_EXT) for f in changed):
            continue
        before = await _status_paths(repo)
        code, out, timed_out, _ = await run_process(st.build_cmd, repo / st.root,
                                                    s.BUILD_TIMEOUT_SEC)
        await _undo_build_output(repo, before)
        if code != 0 or timed_out:
            ok = False
            outs.append(("build timed out\n" if timed_out else "") + out[-4000:])
    return ok, "\n".join(outs)


async def _status_paths(repo: Path) -> set[str]:
    code, out, _, _ = await run_process(
        ["git", "status", "--porcelain", "-z", "--untracked-files=normal"], repo, 60)
    return {e[3:] for e in out.split("\0") if len(e) > 3} if code == 0 else set()


async def _undo_build_output(repo: Path, before: set[str]) -> None:
    """Restore tracked files the build rewrote and exclude new untracked output locally
    (.git/info/exclude, never .gitignore)."""
    code, out, _, _ = await run_process(
        ["git", "status", "--porcelain", "-z", "--untracked-files=normal"], repo, 60)
    if code != 0:
        return
    restore, exclude = [], []
    for e in out.split("\0"):
        if len(e) <= 3 or e[3:] in before:
            continue
        status, path = e[:2], e[3:]
        if status == "??":
            exclude.append(path)
        elif "R" not in status and "D" not in status:
            restore.append(path)
    if restore:
        await run_process(["git", "checkout", "--", *restore], repo, 60)
    if exclude:
        ex = repo / ".git" / "info" / "exclude"
        text = ex.read_text(encoding="utf-8") if ex.exists() else ""
        lines = set(text.splitlines())
        add = [f"/{p}" for p in exclude if f"/{p}" not in lines]
        if add:
            if text and not text.endswith("\n"):
                text += "\n"
            ex.write_text(text + "\n".join(add) + "\n", encoding="utf-8")


def _rel_to(path: str, root: str) -> str:
    if root in ("", "."):
        return path
    return path[len(root.rstrip("/")) + 1:]


_NOISE_FRAME = re.compile(r"(site-packages|node_modules|/lib/python\d|\\lib\\python\d|"
                          r"<frozen |_pytest[/\\]|pluggy[/\\]|node:internal)")


def _excerpt(run: TestRun, failing: list[str], reasons: list[str], extra: str,
             max_lines: int, build_out: str = "") -> str:
    lines: list[str] = [f"Verification failed: {'; '.join(reasons) or 'see output'}"]
    by_id = {r.id: r for r in run.results}
    first = next((by_id[t] for t in failing if t in by_id), None)
    if first is not None:
        lines.append(f"First failing test: {first.id}")
        for ln in first.message.splitlines():
            if _NOISE_FRAME.search(ln):
                continue
            lines.append(ln)
    elif run.output_tail:
        lines += [ln for ln in run.output_tail.splitlines()[-max_lines // 2:]
                  if not _NOISE_FRAME.search(ln)]
    if extra:
        lines += ["--- typecheck ---", *extra.splitlines()[-20:]]
    if build_out:
        lines += ["--- build ---", *[ln for ln in build_out.splitlines() if ln.strip()][-20:]]
    summ = summary_line(run.output_tail)
    if summ:
        lines.append(summ)
    if len(lines) > max_lines:
        lines = lines[:max_lines - 2] + ["...", lines[-1]]
    return "\n".join(lines)
