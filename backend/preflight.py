"""Pre-run checks: everything that would otherwise fail an hour into the event.

`run_preflight` returns one `Check` per item; the CLI prints them and exits non-zero if any
failed. Each check is isolated: an exception inside one becomes a failed check, never a crash."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

import httpx

from .config import Settings

ROOT = Path(__file__).resolve().parent.parent
TELEMETRY_TIMEOUT_S = 10.0


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


# ---- individual checks -------------------------------------------------------------------
async def check_models(s: Settings) -> Check:
    from scripts.probe_models import probe_one

    models = s.coding_chain + ([s.MODEL_FAST] if s.MODEL_FAST else [])
    if not s.UPSTREAM_API_KEY or not models:
        return Check("models", False, "UPSTREAM_API_KEY and MODEL_CODING_PRIMARY must be set")
    async with httpx.AsyncClient(timeout=90) as client:
        results = await asyncio.gather(*(probe_one(client, s, m) for m in models))
    bad = [f"{r['model']} (HTTP {r['status']}: {r['detail'][:60]})" for r in results
           if not r["tool_ok"]]
    if bad:
        return Check("models", False, "no valid tool call from " + "; ".join(bad))
    return Check("models", True, f"{len(models)} model(s) returned a tool call")


async def check_push(s: Settings, repo: Path) -> Check:
    proc = await asyncio.create_subprocess_exec(
        "git", "push", "--dry-run", s.GIT_REMOTE, f"HEAD:refs/heads/{s.TARGET_BRANCH}",
        cwd=str(repo), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), s.GIT_TIMEOUT_SEC)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return Check("push dry-run", False, f"timed out after {s.GIT_TIMEOUT_SEC}s")
    if proc.returncode != 0:
        return Check("push dry-run", False, err.decode("utf-8", "replace").strip()[-200:])
    return Check("push dry-run", True, f"{s.GIT_REMOTE}/{s.TARGET_BRANCH} accepts a push")


def check_freeze(s: Settings, now: datetime | None = None) -> Check:
    freeze = s.CODE_FREEZE_AT
    if freeze is None:
        return Check("code freeze", False, "CODE_FREEZE_AT is not set")
    if freeze.tzinfo is None:
        return Check("code freeze", False, "CODE_FREEZE_AT has no timezone offset")
    left = freeze - (now or datetime.now(timezone.utc))
    if left.total_seconds() <= 0:
        return Check("code freeze", False, f"CODE_FREEZE_AT {freeze.isoformat()} is in the past")
    return Check("code freeze", True, f"{int(left.total_seconds() // 60)} min to freeze")


async def check_telemetry(s: Settings) -> Check:
    if not s.TELEMETRY_URL:
        return Check("telemetry", False, "TELEMETRY_URL is not set")
    headers = {"Content-Type": "application/json"}
    if s.TELEMETRY_API_KEY:
        headers["Authorization"] = f"Bearer {s.TELEMETRY_API_KEY}"
    payload: dict = {"preflight": True, "timestamp": datetime.now(timezone.utc).isoformat()}
    if (s.TELEMETRY_FORMAT or "").strip().lower() == "factory_floor":
        from .adapters.telemetry import FLOOR_STAGES
        payload = {"type": "pipeline", "stages": FLOOR_STAGES, "stage": "scout",
                   "status": "working", "now": "Preflight: checking the factory before the run",
                   **s.TELEMETRY_STATIC_FIELDS}
    try:
        async with httpx.AsyncClient(timeout=TELEMETRY_TIMEOUT_S) as client:
            r = await client.post(s.TELEMETRY_URL, json=payload, headers=headers)
    except Exception as e:  # noqa: BLE001 - any failure is a failed check, not a crash
        return Check("telemetry", False, f"unreachable: {type(e).__name__}: {e}"[:200])
    if not 200 <= r.status_code < 300:
        return Check("telemetry", False,
                     f"endpoint returned HTTP {r.status_code}: {r.text[:200]}")
    return Check("telemetry", True, f"HTTP {r.status_code}")


def check_skills(skills_dir: Path | None = None) -> Check:
    from .adapters.skills import load_standards

    skills_dir = skills_dir or ROOT / "skills"
    try:
        std = load_standards(skills_dir)
    except Exception as e:  # noqa: BLE001
        return Check("skills", False, f"{type(e).__name__}: {e}"[:200])
    detail = (f"{len(std.rules)} rule(s), {len(std.checks)} executable check(s), "
              f"{len(std.dependencies)} dependency(ies)")
    if std.warnings:
        detail += f"; {len(std.warnings)} warning(s): {std.warnings[0]}"
    return Check("skills", not std.warnings, detail[:300])


async def check_opencode(s: Settings, home: Path | None = None) -> Check:
    from .core import opencode_runner

    runner = opencode_runner.AgentRunner(s, registry=None, home=home)  # type: ignore[arg-type]
    try:
        caps = await runner.capabilities()
    except FileNotFoundError as e:
        return Check("opencode", False, str(e))
    version = caps.get("version", "")
    if not version:
        return Check("opencode", False, "`opencode --version` printed nothing")
    pinned = s.OPENCODE_VERSION.strip()
    if pinned and pinned not in version:
        return Check("opencode", False, f"version {version!r} does not match pinned {pinned!r}")
    cache = runner.home / "cache"
    if not cache.is_dir() or not any(cache.iterdir()):
        return Check("opencode", False,
                     f"version {version} ok, but the cache at {cache} is cold; run one agent "
                     "task once (e.g. a fixture run) while online")
    note = "" if pinned else " (OPENCODE_VERSION not pinned)"
    return Check("opencode", True, f"version {version}, cache warm{note}")


def check_budgets(s: Settings) -> Check:
    if s.RESERVE_FOR_CR_USD >= s.MAX_RUN_BUDGET_USD:
        return Check("budgets", False, f"RESERVE_FOR_CR_USD ({s.RESERVE_FOR_CR_USD}) must be "
                     f"below MAX_RUN_BUDGET_USD ({s.MAX_RUN_BUDGET_USD})")
    return Check("budgets", True, f"${s.MAX_RUN_BUDGET_USD:.2f} budget, "
                 f"${s.RESERVE_FOR_CR_USD:.2f} CR reserve")


async def check_repo_hygiene(repo: Path) -> Check:
    """Advisory: tracked build by-products. The diff guard and commit step already ignore
    them, so this only reports; it never fails the run."""
    from .core.git_manager import is_junk

    proc = await asyncio.create_subprocess_exec(
        "git", "ls-files", "-z", cwd=str(repo), stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.DEVNULL)
    out, _ = await asyncio.wait_for(proc.communicate(), 30)
    junk = [f for f in out.decode("utf-8", "replace").split("\0") if f and is_junk(f)]
    if not junk:
        return Check("repo hygiene", True, "no tracked build artifacts")
    return Check("repo hygiene", True, f"WARN {len(junk)} tracked build artifact(s), e.g. "
                 f"{junk[0]}; ignored by the diff guard and never committed by the factory")


_PY_MANIFESTS = ("requirements.txt", "requirements-dev.txt", "pyproject.toml", "setup.py",
                 "setup.cfg", "Pipfile")


def check_test_deps(repo: Path) -> Check:
    """Advisory: a FastAPI/Starlette repo needs httpx for TestClient; flag it before a task
    burns its timeout installing it."""
    text = ""
    for path in repo.rglob("*"):
        if path.name in _PY_MANIFESTS and not {"node_modules", ".venv", "venv", ".git"} & set(
                path.relative_to(repo).parts):
            text += path.read_text(encoding="utf-8", errors="replace").lower() + "\n"
    if ("fastapi" in text or "starlette" in text) and "httpx" not in text:
        return Check("test deps", True, "WARN fastapi/starlette is used but httpx (needed by "
                     "TestClient) is not declared; add it as a dev dependency")
    return Check("test deps", True, "no missing test dependency detected")


# ---- runner ------------------------------------------------------------------------------
async def _guard(name: str, fn: Callable[[], Awaitable[Check] | Check]) -> Check:
    try:
        res = fn()
        return await res if asyncio.iscoroutine(res) else res  # type: ignore[return-value]
    except Exception as e:  # noqa: BLE001
        return Check(name, False, f"{type(e).__name__}: {e}"[:200])


async def run_preflight(s: Settings, repo: Path, *, skills_dir: Path | None = None,
                        opencode_home: Path | None = None) -> list[Check]:
    return list(await asyncio.gather(
        _guard("models", lambda: check_models(s)),
        _guard("push dry-run", lambda: check_push(s, repo)),
        _guard("code freeze", lambda: check_freeze(s)),
        _guard("telemetry", lambda: check_telemetry(s)),
        _guard("skills", lambda: check_skills(skills_dir)),
        _guard("opencode", lambda: check_opencode(s, opencode_home)),
        _guard("budgets", lambda: check_budgets(s)),
        _guard("repo hygiene", lambda: check_repo_hygiene(repo)),
        _guard("test deps", lambda: check_test_deps(repo)),
    ))


def render(checks: list[Check]) -> str:
    width = max(len(c.name) for c in checks)
    lines = [f"{'PASS' if c.ok else 'FAIL'}  {c.name.ljust(width)}  {c.detail}" for c in checks]
    failed = sum(not c.ok for c in checks)
    lines.append(f"\n{len(checks) - failed}/{len(checks)} checks passed"
                 + ("" if not failed else f"; {failed} failed"))
    return "\n".join(lines)


def to_json(checks: list[Check]) -> str:
    return json.dumps([c.__dict__ for c in checks], indent=2)
