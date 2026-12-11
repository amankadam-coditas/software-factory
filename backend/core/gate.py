"""Final gate: the checks that decide what the run ships.

In order: full suite against the baseline; contract coverage over base..HEAD (one targeted
builder task for missing tokens); deterministic standards checks; a scan of added lines for
secrets, debug statements, focused tests and leftover TODOs; an optional LLM compliance review
(only blockers get a fix, one task for all of them); COMPLIANCE_REPORT.json; HEAD pushed.
Warnings never trigger fixes."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..adapters.skills import (AddedLine, CompiledStandards, Finding, added_lines, rules_for,
                               run_checks)
from ..config import Settings
from ..models import Event, GateReport, RunState, ScoutResult, Task
from . import opencode_runner
from .contract_tokens import coverage
from .deadline import DeadlineGovernor
from .git_manager import GitManager, PushFailed, is_test_file
from .planner import load_tokens
from .prompting import render
from .verifier import verify

REVIEW_DIFF_MAX = 24000
FixRunner = Callable[[Task], Awaitable[bool]]

_SECRETS = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key id"),
    (re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----"), "private key"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"), "API key (sk-...)"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), "GitHub token"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), "Slack token"),
    (re.compile(r"(?i)\b(?:api[_-]?key|secret|token|passw(?:or)?d|auth)\w*\s*[:=]\s*"
                r"['\"](?![^'\"]*(?:example|changeme|your|xxx|placeholder|dummy|test|\$\{|<))"
                r"[A-Za-z0-9_\-/+=.]{16,}['\"]"), "hard-coded credential"),
]
_FOCUSED = re.compile(r"\b(?:it|test|describe|context)\.only\s*\(|\b(?:fit|fdescribe)\s*\(")
_DEBUG_PY_BLOCK = re.compile(r"\bbreakpoint\s*\(\s*\)|\bpdb\.set_trace\s*\(|\bipdb\.set_trace\s*\(")
_DEBUG_PY = re.compile(r"(?<![\w.])print\s*\(")
_DEBUG_JS_BLOCK = re.compile(r"^\s*debugger\s*;?\s*$")
_DEBUG_JS = re.compile(r"\bconsole\.log\s*\(")
_TODO = re.compile(r"\b(?:TODO|FIXME|XXX|HACK)\b")
_JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte")


def scan_added(diff: str) -> list[Finding]:
    """Secrets, debug statements, focused tests and TODO markers on added lines."""
    out: list[Finding] = []
    for a in added_lines(diff):
        is_test = is_test_file(a.file) or "/tests/" in f"/{a.file}"
        text = a.text
        for rx, what in _SECRETS:
            if rx.search(text):
                out.append(Finding(rule_id="secret", file=a.file, line=a.line, severity="BLOCKER",
                                   message=f"possible {what} in added code"))
                break
        if _FOCUSED.search(text):
            out.append(Finding(rule_id="focused-test", file=a.file, line=a.line,
                               severity="BLOCKER",
                               message="focused test (.only / fit) would skip the rest of the suite"))
        if not is_test:
            if a.file.endswith(".py"):
                if _DEBUG_PY_BLOCK.search(text):
                    out.append(Finding(rule_id="debug-statement", file=a.file, line=a.line,
                                       severity="BLOCKER", message="debugger breakpoint left in code"))
                elif _DEBUG_PY.search(text) and not text.lstrip().startswith("#"):
                    out.append(Finding(rule_id="debug-statement", file=a.file, line=a.line,
                                       message="print( left in code"))
            elif a.file.endswith(_JS_EXT):
                if _DEBUG_JS_BLOCK.search(text):
                    out.append(Finding(rule_id="debug-statement", file=a.file, line=a.line,
                                       severity="BLOCKER", message="debugger statement left in code"))
                elif _DEBUG_JS.search(text):
                    out.append(Finding(rule_id="debug-statement", file=a.file, line=a.line,
                                       message="console.log left in code"))
        if _TODO.search(text):
            out.append(Finding(rule_id="todo-marker", file=a.file, line=a.line,
                               message="TODO/FIXME marker added"))
    return out


def _last_json_array(text: str) -> list | None:
    dec = json.JSONDecoder()
    last: list | None = None
    i = 0
    while True:
        i = text.find("[", i)
        if i < 0:
            return last
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        if isinstance(obj, list):
            last = obj
        i = end


def parse_review(text: str, rule_ids: set[str]) -> list[Finding] | None:
    """Findings from the review answer; None if the answer held no JSON array. A BLOCKER that
    names no listed rule is a warning (the review may only block on a listed rule)."""
    arr = _last_json_array(text or "")
    if arr is None:
        return None
    out: list[Finding] = []
    for item in arr:
        if not isinstance(item, dict) or not item.get("message"):
            continue
        sev = "BLOCKER" if str(item.get("severity", "")).upper() == "BLOCKER" else "WARNING"
        rid = str(item.get("rule_id", ""))
        msg = str(item["message"])
        if sev == "BLOCKER" and rid not in rule_ids:
            sev, msg = "WARNING", f"{msg} (not tied to a listed rule)"
        try:
            line = int(item.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        out.append(Finding(rule_id=rid or "review", file=str(item.get("file", "")), line=line,
                           message=msg, severity=sev))  # type: ignore[arg-type]
    return out


def _record(report: GateReport, findings: list[Finding], source: str) -> None:
    for f in findings:
        report.findings.append({**f.model_dump(), "source": source})


async def final_gate(state: RunState, *, git: GitManager, settings: Settings, scout: ScoutResult,
                     standards: CompiledStandards | None = None,
                     governor: DeadlineGovernor | None = None, run_fix: FixRunner | None = None,
                     emit: Callable[[Event], None] | None = None) -> GateReport:
    repo = git.repo
    factory = repo / ".factory"
    standards = standards or CompiledStandards()
    report = GateReport()

    def log(type_: str, **data: Any) -> None:
        if emit:
            emit(Event(type=type_, data=data))

    def may(kind: str) -> bool:
        return governor is None or governor.may_start(kind)  # type: ignore[arg-type]

    base = state.base_commit_sha or await git.head()
    n_fix = 0

    async def fix(title: str, description: str, files: list[str], tokens: list[str]) -> bool:
        nonlocal n_fix
        if run_fix is None:
            return False
        n_fix += 1
        t = Task(id=f"G-{n_fix:02d}", title=title, description=description, kind="feature",
                 target_files=sorted(set(files)), test_targets=[], contract_tokens=tokens,
                 replanned=True)
        report.fix_tasks.append(t.id)
        ok = await run_fix(t)
        log("gate_fix", task=t.id, shipped=ok)
        return ok

    # 1. full suite against the baseline
    verdict = await verify(None, scout, git, full=True, since=base, settings=settings)
    report.suite_ok = verdict.passed
    report.suite_reasons = verdict.reasons
    report.n_passed, report.n_failed = verdict.run.n_passed, verdict.run.n_failed
    report.regressions = verdict.regressions
    state.tests_current_passed = verdict.run.n_passed
    state.tests_current_failed = verdict.run.n_failed
    state.tests_regressions = len(verdict.regressions)
    log("test_run", stage="GATE", passed=verdict.passed, n_passed=verdict.run.n_passed,
        n_failed=verdict.run.n_failed, regressions=verdict.regressions, reasons=verdict.reasons)

    # 2. contract coverage, one targeted task for what is missing
    tokens = load_tokens(factory)

    async def coverage_now() -> tuple[str, list[str], Any]:
        d = await git.diff(base)
        ch = await git.changed_files(base)
        return d, ch, coverage(tokens, d, repo, ch)

    diff, changed, cov = await coverage_now()
    if cov.missing:
        if may("task") and run_fix is not None:
            files = sorted({f for t in state.tasks if t.status == "DONE" for f in t.target_files
                            if not is_test_file(f)})
            await fix("Cover missing contract identifiers",
                      "These identifiers from the request are missing from the delivered change: "
                      + ", ".join(f"`{m}`" for m in cov.missing) +
                      ". Add the behaviour they name, using each identifier exactly as written.",
                      files, list(cov.missing))
            diff, changed, cov = await coverage_now()
        else:
            report.notes.append("contract tokens missing and no time or runner to fix them")
    report.contracts_present, report.contracts_missing = cov.present, cov.missing

    # 3 + 4. deterministic standards checks and the added-lines scan
    def deterministic() -> tuple[list[Finding], list[Finding]]:
        return run_checks(diff, repo, settings, standards), scan_added(diff)

    checks, scans = deterministic()
    _record(report, checks, "standards_check")
    _record(report, scans, "scan")

    # 5. LLM review on the same diff; only blockers matter
    review: list[Finding] = []
    src_files = [f for f in changed if not is_test_file(f)]
    rules = rules_for(src_files, standards)
    if not rules:
        report.llm_review = "not run: no standards rules apply"
    elif not may("compliance_review"):
        report.llm_review = "refused by the deadline governor or credit reserve"
    else:
        shown = diff if len(diff) <= REVIEW_DIFF_MAX else diff[:REVIEW_DIFF_MAX] + "\n[diff truncated]"
        res = await opencode_runner.run_agent(
            render("compliance_review.md", rules=rules, diff=shown), agent="plan", tier="fast",
            repo=repo, task_id="GATE", stage="GATE", timeout_s=settings.TASK_TIMEOUT_SEC,
            optional=True)
        parsed = parse_review(res.final_text, {r.id for r in standards.rules})
        if parsed is None:
            why = "timed out" if res.timed_out else "budget refused" if res.budget_exhausted \
                else "no JSON array in the answer"
            report.llm_review = f"failed: {why}"
        else:
            review, report.llm_review = parsed, "ran"
            _record(report, review, "llm_review")

    blockers = [f for f in [*checks, *scans, *review] if f.severity == "BLOCKER"]
    if blockers:
        if may("compliance_fix") and run_fix is not None:
            lines = [f"- {b.file}:{b.line} [{b.rule_id}] {b.message}" for b in blockers[:30]]
            ok = await fix("Fix standards blockers",
                           "Fix exactly these violations and nothing else:\n" + "\n".join(lines),
                           [b.file for b in blockers if b.file], [])
            if ok:
                diff, changed, cov = await coverage_now()
                report.contracts_present, report.contracts_missing = cov.present, cov.missing
                # Deterministic findings are recomputed on the fixed diff; the review's
                # blockers count as fixed, its warnings stay.
                report.findings = [f for f in report.findings
                                   if f["source"] == "llm_review" and f["severity"] == "WARNING"]
                checks, scans = deterministic()
                _record(report, checks, "standards_check")
                _record(report, scans, "scan")
            else:
                report.notes.append("the compliance fix did not pass verification and was rolled back")
        else:
            report.notes.append("blockers found but no fix was allowed (deadline, credit reserve "
                                "or CR reserve)")

    # 7. every change has tests: a shipped feature with no factory-written test is a finding,
    # and the orchestrator answers it with another QA round while time allows. The feature
    # itself is never reverted for this.
    shipped = [t for t in state.tasks if t.status == "DONE" and t.kind == "feature"]
    if shipped and not git.factory_tests:
        report.needs_tests = True
        report.findings.append({"rule_id": "testing-required", "file": "", "line": 0,
                                "severity": "BLOCKER", "source": "gate",
                                "message": "the change shipped without any new test"})

    # 6. HEAD pushed, report written
    report.head = await git.head()
    if git.auto_push:
        try:
            if await git.remote_head() != report.head:
                await git.push()
            report.pushed = True
            state.last_pushed_sha = report.head
        except PushFailed as e:
            report.notes.append(f"push failed: {e}")
    else:
        report.pushed = False
    state.gate_head = report.head
    out = json.loads(report.model_dump_json())
    out["blockers"] = len(report.blockers)
    (factory / "COMPLIANCE_REPORT.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    log("gate_report", suite_ok=report.suite_ok, contracts_missing=report.contracts_missing,
        blockers=len(report.blockers), warnings=len(report.findings) - len(report.blockers),
        llm_review=report.llm_review, pushed=report.pushed)
    return report
