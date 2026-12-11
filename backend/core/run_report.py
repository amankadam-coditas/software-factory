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
             "change_requests.json", "baseline.json")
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
