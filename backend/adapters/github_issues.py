"""New stories arrive as GitHub issues in the target repo: poll them with the `gh` CLI and
submit each new open issue to the change-request queue (channel "github").

Issues already open when the run starts are recorded as the baseline and left alone unless
GITHUB_ISSUES_INCLUDE_EXISTING is set. Seen issue numbers survive a restart in
`.factory/github_issues.json`. Failures (no `gh`, no auth, not a GitHub remote) are reported
once and polling carries on; they never stop the run."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any, Awaitable, Callable

from ..config import Settings
from ..models import Event

Lister = Callable[[], Awaitable[list[dict[str, Any]]]]
FIELDS = "number,title,body,createdAt,author,url"


def issue_text(issue: dict[str, Any]) -> str:
    body = (issue.get("body") or "").strip()
    head = f"GitHub issue #{issue.get('number')}: {(issue.get('title') or '').strip()}"
    return f"{head}\n\n{body}" if body else head


class GitHubIssues:
    def __init__(self, repo: Path, queue: Any, settings: Settings,
                 emit: Callable[[Event], None] | None = None, lister: Lister | None = None) -> None:
        self.repo = Path(repo)
        self.queue = queue
        self.settings = settings
        self._emit = emit
        self._lister = lister or self._gh_list
        self.path = self.repo / ".factory" / "github_issues.json"
        self.baseline: set[int] | None = None
        self.taken: set[int] = set()
        self._reported_error = False
        self._load()

    # ---- persistence ---------------------------------------------------------------------
    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.baseline = set(data.get("baseline", []))
        self.taken = set(data.get("taken", []))

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"baseline": sorted(self.baseline or []),
                                   "taken": sorted(self.taken)}, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---- gh ------------------------------------------------------------------------------
    async def _gh_list(self) -> list[dict[str, Any]]:
        gh = shutil.which("gh")
        if not gh:
            raise RuntimeError("the GitHub CLI `gh` is not installed")
        proc = await asyncio.create_subprocess_exec(
            gh, "issue", "list", "--state", "open", "--limit",
            str(self.settings.GITHUB_ISSUES_MAX), "--json", FIELDS,
            cwd=str(self.repo), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), self.settings.GIT_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError("gh issue list timed out")
        if proc.returncode != 0:
            raise RuntimeError(err.decode("utf-8", "replace").strip()[:300] or
                               f"gh exited {proc.returncode}")
        data = json.loads(out.decode("utf-8", "replace") or "[]")
        return data if isinstance(data, list) else []

    # ---- one pass ------------------------------------------------------------------------
    async def check(self) -> list[int]:
        """Submit every new open issue, oldest first. Returns the numbers submitted."""
        issues = sorted((i for i in await self._lister() if isinstance(i.get("number"), int)),
                        key=lambda i: i["number"])
        if self.baseline is None:
            self.baseline = set() if self.settings.GITHUB_ISSUES_INCLUDE_EXISTING else \
                {i["number"] for i in issues}
            self._save()
            self._event("github_issues_baseline", open=sorted(self.baseline),
                        include_existing=self.settings.GITHUB_ISSUES_INCLUDE_EXISTING)
        submitted = []
        for issue in issues:
            n = issue["number"]
            if n in self.baseline or n in self.taken:
                continue
            cr = await self.queue.submit(issue_text(issue), "github", operator_relayed=False)
            self.taken.add(n)
            self._save()
            submitted.append(n)
            self._event("github_issue", number=n, cr=cr.id, title=(issue.get("title") or "")[:200],
                        url=issue.get("url", ""))
        return submitted

    async def run(self) -> None:
        if not self.settings.GITHUB_ISSUES:
            return
        while True:
            try:
                await self.check()
                self._reported_error = False
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - polling never blocks the run
                if not self._reported_error:
                    self._reported_error = True
                    self._event("error", where="github_issues",
                                message=f"{type(e).__name__}: {e}"[:300])
            await asyncio.sleep(max(self.settings.GITHUB_ISSUES_POLL_SEC, 5))

    def _event(self, type_: str, **data: Any) -> None:
        if self._emit:
            try:
                self._emit(Event(type=type_, data=data))
            except Exception:  # noqa: BLE001
                pass
