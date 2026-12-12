"""The run's trail, readable from the fork: RUN_REPORT.md plus the factory's own artifacts.

`report_files` gathers what goes on the report branch (or into an export bundle). Every file
is scrubbed of the configured secrets before it leaves `.factory/`. Nothing here touches the
target repo's working tree."""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Any

from ..config import Settings
from ..models import RunState

# Artifacts copied next to RUN_REPORT.md, in this order.
ARTIFACTS = ("STATUS.md", "INCEPTION_SPEC.md", "ASSUMPTIONS.md", "TASKS.json",
             "CONTRACT_TOKENS.json", "QA_REPORT.json", "COMPLIANCE_REPORT.json", "REPO_MAP.md",
             "change_requests.json", "baseline.json", "BROWSER_REPORT.json")
# Logs, kept to their newest part when large.
LOGS = ("events.jsonl", "ledger.jsonl")
# Never copied into an export bundle.
EXPORT_SKIP = {"venv", "results", "prompts", "node_modules", "inbox", "screens"}


def _cell(text: Any, limit: int = 80) -> str:
    s = " ".join(str(text if text is not None else "").split())
    s = s.replace("|", "\\|")
    return s if len(s) <= limit else s[:limit - 1] + "…"


def build_report(state: RunState, *, status: str = "", totals: Any = None) -> str:
    st = state
    out = [f"# ForgeLine run `{st.run_id}`", "",
           f"- started: {st.started_at.isoformat()}",
           f"- stage: {st.stage}{' (finished)' if st.finished else ''}",
           f"- base commit: `{st.base_commit_sha or '-'}`",
           f"- last pushed commit: `{st.last_pushed_sha or '-'}`", ""]
    if status:
        out += ["## Status", "", "```text", status, "```", ""]
    out += ["## Feature request", "", st.feature.strip()[:4000], ""]

    out += ["## Tasks", "", "| id | title | kind | origin | status | retries | commit |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    for t in st.tasks:
        out.append(f"| {t.id} | {_cell(t.title, 60)} | {t.kind} | {t.origin} | {t.status} | "
                   f"{t.retries} | `{(t.commit_sha or '')[:10]}` |")
    if not st.tasks:
        out.append("| - | no tasks planned | | | | | |")
    out.append("")

    out += ["## Change requests", ""]
    for c in st.change_requests:
        how = "relayed by the operator" if c.operator_relayed else f"via {c.channel}"
        state_ = "absorbed" if c.absorbed else "failed" if c.failed else \
            "planned" if c.planned else "received"
        out.append(f"- **{c.id}** ({how}, {c.received_at.isoformat()}): {state_}; "
                   f"tasks {', '.join(c.task_ids) or '-'}. {_cell(c.text, 300)}")
    if not st.change_requests:
        out.append("- none")
    out.append("")

    out += ["## Tests", "",
            f"- baseline passed: {st.tests_baseline_passed}",
            f"- now: {st.tests_current_passed} passed, {st.tests_current_failed} failed, "
            f"{st.tests_regressions} regressions",
            f"- QA tests added: {st.qa_tests_added}"]
    if st.known_gaps:
        out.append("- known gaps (spec tests the code still fails; dropped to keep HEAD green):")
        out += [f"  - `{g.get('id')}`: {_cell(g.get('reason'), 200)}" for g in st.known_gaps]
    out.append("")

    out += ["## Human inputs", ""]
    out += [f"- {h.get('at', '')} **{h.get('kind', '')}**: {_cell(h.get('summary'), 300)}"
            for h in st.human_inputs] or ["- none"]
    out.append(f"- auto-resolved escalations (no human): {st.auto_resolved_escalations}")
    out.append("")

    if totals is not None:
        out += ["## Spend", "",
                f"- LLM calls: {totals.calls}, failovers: {totals.failovers}",
                f"- tokens: {totals.total_tokens} (prompt {totals.prompt_tokens}, "
                f"completion {totals.completion_tokens})",
                f"- estimated cost: ${totals.cost_usd:.4f} (nominal prices; see ledger.jsonl)", ""]

    out += ["## Commits", ""]
    out += [f"- `{c}`" for c in st.commits] or ["- none"]
    out.append("")
    return "\n".join(out)


def _secrets(settings: Settings) -> list[str]:
    return [v for v in (settings.UPSTREAM_API_KEY, settings.TELEMETRY_API_KEY,
                        *settings.TELEMETRY_EXTRA_HEADERS.values(),
                        *settings.UPSTREAM_EXTRA_HEADERS.values())
            if v and len(v) >= 6]


def scrub(data: bytes, secrets: list[str]) -> bytes:
    text = data.decode("utf-8", "replace")
    for s in secrets:
        text = text.replace(s, "[redacted]")
    # Per-task proxy keys are local and short-lived, but they are keys: never publish them.
    text = re.sub(r"\bfl-[A-Za-z0-9_.-]+-[0-9a-f]{6,}\b", "fl-[redacted]", text)
    return text.encode("utf-8")


def _tail(data: bytes, limit: int) -> bytes:
    if len(data) <= limit:
        return data
    cut = data[-limit:]
    nl = cut.find(b"\n")
    return cut[nl + 1:] if nl >= 0 else cut


def report_files(state: RunState, factory: Path, settings: Settings, *, status: str = "",
                 totals: Any = None) -> dict[str, bytes]:
    """RUN_REPORT.md and the run's artifacts, scrubbed and size-bounded."""
    secrets = _secrets(settings)
    files: dict[str, bytes] = {
        "RUN_REPORT.md": build_report(state, status=status, totals=totals).encode("utf-8")}
    budget = settings.REPORT_MAX_BYTES
    for name in ARTIFACTS:
        p = factory / name
        if p.is_file():
            files[name] = _tail(p.read_bytes(), budget)
    for name in LOGS:
        p = factory / name
        if p.is_file():
            files[name] = _tail(p.read_bytes(), budget)
    return {k: scrub(v, secrets) for k, v in files.items()}


def export_bundle(factory: Path, settings: Settings) -> bytes:
    """A zip of `.factory/` without environments and scratch, with secrets scrubbed."""
    secrets = _secrets(settings)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(factory.rglob("*")):
            rel = p.relative_to(factory)
            if not p.is_file() or rel.parts[0] in EXPORT_SKIP or p.suffix in (".index", ".lock"):
                continue
            try:
                zf.writestr(rel.as_posix(), scrub(p.read_bytes(), secrets))
            except OSError:
                continue
    return buf.getvalue()


# ---- trail on the target branch ---------------------------------------------------------
TRAIL_DIRS = ("screens", "prompts", "agent-logs")   # copied from .factory/, newest first
BINARY = (".png", ".jpg", ".jpeg", ".webp")             # copied as they are, never scrubbed


def trail_files(state: RunState, factory: Path, settings: Settings, *, status: str = "",
                totals: Any = None, models: dict[str, Any] | None = None) -> dict[str, bytes]:
    """Repo-relative path -> scrubbed bytes: TRAIL_DOC at the top, everything else under
    TRAIL_DIR. Each file keeps its newest TRAIL_FILE_MAX_BYTES; once TRAIL_MAX_BYTES is
    reached, older prompts and agent logs are left out (listed in the trail's index)."""
    base = settings.TRAIL_DIR.strip().strip("/")
    if not base:
        return {}
    per_file = settings.TRAIL_FILE_MAX_BYTES
    secrets = _secrets(settings)
    out: dict[str, bytes] = {}
    for name, data in report_files(state, factory, settings, status=status,
                                   totals=totals).items():
        out[f"{base}/{name}"] = _tail(data, per_file)
    used = sum(map(len, out.values()))
    left_out: list[str] = []
    for sub in TRAIL_DIRS:
        d = factory / sub
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*"), key=lambda x: x.name, reverse=True):
            if not p.is_file():
                continue
            rel = f"{base}/{sub}/{p.name}"
            try:
                raw = p.read_bytes()
                if p.suffix.lower() in BINARY:
                    if len(raw) > per_file:
                        left_out.append(rel)
                        continue
                    data = raw
                else:
                    data = scrub(_tail(raw, per_file), secrets)
            except OSError:
                continue
            if used + len(data) > settings.TRAIL_MAX_BYTES:
                left_out.append(rel)
                continue
            out[rel] = data
            used += len(data)
    if left_out:
        out[f"{base}/LEFT_OUT.txt"] = ("Left out to keep the trail under "
                                       f"{settings.TRAIL_MAX_BYTES} bytes:\n"
                                       + "\n".join(sorted(left_out)) + "\n").encode("utf-8")
    doc = settings.TRAIL_DOC.strip()
    if doc:
        out[doc] = scrub(factory_md(state, factory, settings, totals=totals,
                                    models=models).encode("utf-8"), secrets)
    return out


def _bullets(text: str, limit: int = 12) -> list[str]:
    rows = [ln.strip() for ln in text.splitlines() if ln.strip().startswith(("-", "*"))]
    rows = [("- " + r.lstrip("-* ").strip()) for r in rows]
    return rows[:limit] + ([f"- ... {len(rows) - limit} more in the trail"]
                           if len(rows) > limit else [])


def _browser_lines(factory: Path, base: str) -> list[str]:
    p = factory / "BROWSER_REPORT.json"
    if not p.is_file():
        return []
    try:
        import json
        r = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if r.get("skipped_reason") or r.get("error"):
        return [f"- Real-browser check did not run: "
                f"{_cell(r.get('skipped_reason') or r.get('error'), 200)}"]
    pages = r.get("pages", [])
    errs = sum(len(x.get("console_errors", [])) + len(x.get("page_errors", [])) for x in pages)
    out = [f"- Real-browser check (headless Chrome): {len(pages)} page(s) opened from the home "
           f"page by clicking links and by the spec's routes, {errs} browser error(s); "
           f"screenshots in `{base}/screens/`, details in `{base}/BROWSER_REPORT.json`."]
    if r.get("prep"):
        out.append(f"  - app prepared first: {'; '.join(r['prep'])}"[:400])
    if r.get("signed_in") is not None:
        out.append("  - signed in with the seed user from the repo's sample data"
                   if r["signed_in"] else "  - stopped at the sign-in page")
    if r.get("testids_found") or r.get("testids_missing"):
        out.append(f"  - spec test ids on screen: {', '.join(r.get('testids_found', [])) or 'none'}"
                   + (f"; not reached: {', '.join(r['testids_missing'])}"
                      if r.get("testids_missing") else ""))
    return out


def factory_md(state: RunState, factory: Path, settings: Settings, *, totals: Any = None,
               models: dict[str, Any] | None = None) -> str:
    """FACTORY.md: how the factory works, how it tested its own work, the decisions it
    made and why, where it got stuck and what people did. Generated from the run's state."""
    st = state
    base = settings.TRAIL_DIR.strip().strip("/") or ".factory"
    done = [t for t in st.tasks if t.status == "DONE"]
    dropped = [t for t in st.tasks if t.status in ("SKIPPED", "CANCELLED")]
    retried = [t for t in st.tasks if t.retries]
    out = ["# FACTORY.md", "",
           "This change was written, tested and committed by ForgeLine, an autonomous software "
           f"factory. Every commit after the base commit `{(st.base_commit_sha or '-')[:10]}` "
           "is authored by `ForgeLine`; every human input is listed below.", "",
           "## How the factory works", "",
           "One orchestrator drives coding agents (OpenCode) through fixed stages, each "
           "bounded by a timeout and a deadline governor that ships less rather than red:", "",
           "1. **scout**: install every package, start services (Docker Compose), run the "
           "existing tests to record the green baseline, map the repository.",
           "2. **plan**: turn the problem statement into acceptance criteria, exact contract "
           "identifiers and small ordered tasks, each with the files it may touch and its tests.",
           "3. **build / verify**: one agent per task writes code and tests; the factory runs "
           "the tests, type check and build itself and judges by exit codes, never by what the "
           "agent says. A failed check goes back to the agent with the error (bounded retries); "
           "a task that cannot pass is rolled back.",
           "4. **qa**: a separate agent writes acceptance tests from the spec, not from the code.",
           "5. **gate**: a second check before every push: a review agent that did not write "
           "the code reads the diff against the spec and the standards, plus deterministic "
           "checks (original tests untouched, contract identifiers, UI library rules, debug "
           "leftovers).",
           "6. **push**: only verified commits reach main, so main is green after every push.",
           "7. **listen**: new stories (GitHub issues, change requests) are planned as deltas "
           "and go through the same stages until the freeze.", "",
           "## How it tested its own work", "",
           f"- Baseline before any change: {st.tests_baseline_passed} tests passing. Tests that "
           "existed at the base commit are never edited or deleted (checked on every commit).",
           f"- Now: {st.tests_current_passed} passing, {st.tests_current_failed} failing, "
           f"{st.tests_regressions} regressions.",
           f"- Acceptance tests added by the QA agent: {st.qa_tests_added}.",
           *_browser_lines(factory, base),
           f"- Tasks shipped: {len(done)} of {len(st.tasks)}; commits: {len(st.commits)}; "
           f"last pushed: `{(st.last_pushed_sha or '-')[:10]}`.", ""]
    out += ["## Decisions it made, and why", ""]
    assumptions = factory / "ASSUMPTIONS.md"
    rows = _bullets(assumptions.read_text(encoding="utf-8", errors="replace")) \
        if assumptions.is_file() else []
    out += rows or ["- No open questions: the spec was followed as written."]
    out.append(f"- Questions it decided itself (no human available in time): "
               f"{st.auto_resolved_escalations}.")
    for t in dropped:
        out.append(f"- Dropped {t.id} ({_cell(t.title, 60)}) to keep main green before "
                   f"the freeze.")
    out.append("")
    out += ["## Where it got stuck, and what people did", ""]
    for t in retried:
        note = _cell(t.notes[-1], 160) if t.notes else "a check failed"
        out.append(f"- {t.id} needed {t.retries} fix round(s): {note}")
    for g in st.known_gaps:
        out.append(f"- Known gap `{g.get('id')}`: {_cell(g.get('reason'), 160)}")
    if st.error:
        out.append(f"- The run stopped: {_cell(st.error, 200)}")
    if not (retried or st.known_gaps or st.error):
        out.append("- Nothing blocked the run.")
    out.append(f"- Human interventions: {st.human_interventions}.")
    out += [f"  - {h.get('at', '')} {h.get('kind', '')}: {_cell(h.get('summary'), 200)}"
            for h in st.human_inputs]
    out.append("")
    if totals is not None:
        out += ["## Cost", "",
                f"- {totals.calls} model calls, {totals.total_tokens} tokens "
                f"(input {totals.prompt_tokens}, output {totals.completion_tokens})."]
        for name, t in sorted((models or {}).items()):
            out.append(f"  - `{name}`: {t.calls} calls, {t.prompt_tokens} in, "
                       f"{t.completion_tokens} out")
        out.append("")
    out += ["## The trail", "",
            f"- `{base}/RUN_REPORT.md`: tasks, change requests, tests, human inputs, commits.",
            f"- `{base}/events.jsonl`: every event of the run, in order.",
            f"- `{base}/ledger.jsonl`: every model call with tokens and cost.",
            f"- `{base}/prompts/`: every prompt sent to an agent.",
            f"- `{base}/agent-logs/`: every agent's raw output.",
            f"- `{base}/screens/`: screenshots from the real-browser check.",
            f"- `{base}/INCEPTION_SPEC.md`, `TASKS.json`, `QA_REPORT.json`, "
            "`COMPLIANCE_REPORT.json`: the spec, the plan and the checks.", ""]
    return "\n".join(out)
