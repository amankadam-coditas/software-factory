"""Runs one headless OpenCode session against the target repo, through the proxy."""
from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

from ..config import Settings
from ..models import Event
from ..proxy.llm_proxy import BUDGET_CODE, KeyRegistry
from .proc import ProcessTree, spawn_kwargs

IS_WINDOWS = sys.platform == "win32"
STREAM_LIMIT = 16 * 1024 * 1024          # one NDJSON line can carry a large tool output
STDERR_TAIL = 4000
PROVIDER_ID = "factory-proxy"

# Secrets the agent's shell must never see. Provider keys are removed too, so OpenCode
# cannot discover any upstream other than the proxy.
_SCRUB_ENV = {"UPSTREAM_API_KEY", "TELEMETRY_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
              "OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "GROQ_API_KEY",
              "MISTRAL_API_KEY", "DEEPSEEK_API_KEY", "XAI_API_KEY", "TOGETHER_API_KEY",
              "NVIDIA_API_KEY", "NGC_API_KEY", "AZURE_OPENAI_API_KEY", "AWS_ACCESS_KEY_ID",
              "AWS_SECRET_ACCESS_KEY", "GITHUB_TOKEN", "GH_TOKEN"}


@dataclass
class AgentResult:
    exit_code: int
    timed_out: bool
    budget_exhausted: bool
    session_id: str | None
    final_text: str
    events: list[dict] = field(default_factory=list)
    duration_s: float = 0.0
    stderr_tail: str = ""
    cancelled: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.budget_exhausted

    @property
    def failure_reason(self) -> str:
        """Why the run failed, from the exit code, error events and stderr. '' when ok."""
        if self.ok:
            return ""
        if self.timed_out:
            return "timed out"
        if self.budget_exhausted:
            return "ran out of its token/turn budget"
        errs = [str(e.get("error") or e.get("part") or e)[:300] for e in self.events
                if e.get("type") == "error"]
        detail = errs[-1] if errs else (self.stderr_tail.strip()[-400:] or self.final_text.strip()[-300:])
        return f"exited with code {self.exit_code}" + (f": {detail}" if detail else " (no error output)")


class AgentRunner:
    def __init__(self, settings: Settings, registry: KeyRegistry,
                 emit: Callable[[Event], None] | None = None, *,
                 home: Path | None = None, kill_grace_s: float = 5.0) -> None:
        self.settings = settings
        self.registry = registry
        self._emit = emit
        self.home = Path(home or Path.home() / ".forgeline" / "opencode")
        self.kill_grace_s = kill_grace_s
        self._caps: dict[str, Any] | None = None
        self._caps_lock = asyncio.Lock()
        self.current_proc: asyncio.subprocess.Process | None = None
        self._current_tree: ProcessTree | None = None

    # ---- binary and capabilities ---------------------------------------------
    def base_command(self) -> list[str]:
        if self.settings.OPENCODE_BIN.strip():
            return _split_command(self.settings.OPENCODE_BIN)
        found = shutil.which("opencode")
        if not found:
            raise FileNotFoundError("opencode is not on PATH; set OPENCODE_BIN")
        if IS_WINDOWS and not found.lower().endswith(".exe"):
            # The npm shim runs through cmd.exe, which mangles prompt quoting.
            # Call the native binary it wraps instead.
            exe = Path(found).parent / "node_modules" / "opencode-ai" / "bin" / "opencode.exe"
            if exe.exists():
                return [str(exe)]
        return [found]

    async def capabilities(self) -> dict[str, Any]:
        """Checked once: version and whether `run` needs --auto to skip permission prompts."""
        async with self._caps_lock:
            if self._caps is not None:
                return self._caps
            base = self.base_command()
            version = await _capture([*base, "--version"], timeout=60)
            help_text = await _capture([*base, "run", "--help"], timeout=60)
            self._caps = {"version": version.strip().splitlines()[-1] if version.strip() else "",
                          "auto_flag": "--auto" in help_text,
                          "pure_flag": "--pure" in help_text}
            return self._caps

    # ---- config ---------------------------------------------------------------
    def write_config(self, config_home: Path, key: str) -> Path:
        cfg_dir = config_home / "opencode"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        config = {
            "$schema": "https://opencode.ai/config.json",
            "autoupdate": False,
            "share": "disabled",
            "enabled_providers": [PROVIDER_ID],
            "model": f"{PROVIDER_ID}/coding",
            "small_model": f"{PROVIDER_ID}/fast",
            "provider": {
                PROVIDER_ID: {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": "ForgeLine proxy",
                    "options": {"baseURL": f"http://127.0.0.1:{self.settings.PROXY_PORT}/v1",
                                "apiKey": key},
                    "models": {"coding": {"name": "coding", "tool_call": True},
                               "fast": {"name": "fast", "tool_call": True}},
                },
            },
            "permission": {"edit": "allow", "bash": "allow", "webfetch": "deny"},
        }
        path = cfg_dir / "opencode.json"
        path.write_text(json.dumps(config, indent=2), encoding="utf-8")
        return path

    def _env(self, config_home: Path, state_home: Path, config_path: Path,
             repo: Path) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items()
               if k.upper() not in _SCRUB_ENV and k.upper() not in ("PWD", "OLDPWD")}
        # OpenCode trusts $PWD over the real cwd. An inherited PWD (Git Bash sets one)
        # would point the agent at the factory's own directory instead of the target repo.
        env["PWD"] = str(repo)
        data = self.home / "data"
        cache = self.home / "cache"
        data.mkdir(parents=True, exist_ok=True)
        cache.mkdir(parents=True, exist_ok=True)
        env.update({
            "XDG_CONFIG_HOME": str(config_home),
            "XDG_STATE_HOME": str(state_home),
            "XDG_DATA_HOME": str(data),
            "XDG_CACHE_HOME": str(cache),
            "OPENCODE_CONFIG": str(config_path),
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_SHARE": "1",
            "CI": env.get("CI", "1"),          # keeps test runners non-interactive
            "NO_COLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1",    # test runs must not dirty tracked .pyc files
        })
        return env

    # ---- run --------------------------------------------------------------------
    async def run(self, prompt: str, *, agent: Literal["plan", "build"],
                  tier: Literal["coding", "fast"], repo: Path, task_id: str, stage: str,
                  timeout_s: int, optional: bool = False, session_id: str | None = None,
                  cr_task: bool = False) -> AgentResult:
        caps = await self.capabilities()
        key = self.registry.issue(task_id, stage, tier, optional=optional, cr_task=cr_task)
        tmp = Path(tempfile.mkdtemp(prefix=f"forgeline-{task_id}-"))
        started = time.monotonic()
        events: list[dict] = []
        sid = session_id
        step_text: list[str] = []
        last_text: list[str] = []
        budget = False
        timed_out = False
        cancelled = False
        stderr_buf = bytearray()
        proc: asyncio.subprocess.Process | None = None
        tree: ProcessTree | None = None
        try:
            config_path = self.write_config(tmp / "config", key)
            (tmp / "state").mkdir()
            repo = Path(repo).resolve()
            env = self._env(tmp / "config", tmp / "state", config_path, repo)
            cmd = [*self.base_command(), "run", "--format", "json", "--agent", agent,
                   "-m", f"{PROVIDER_ID}/{tier}", "--dir", str(repo)]
            if caps.get("auto_flag"):
                cmd.append("--auto")
            if sid:
                cmd += ["--session", sid]
            # Every prompt is kept for the trail; a long one is also how it is passed.
            stamp = f"{task_id}-{stage}-{int(time.time() * 1000)}"
            pfile = repo / ".factory" / "prompts" / f"{stamp}.md"
            pfile.parent.mkdir(parents=True, exist_ok=True)
            pfile.write_text(prompt, encoding="utf-8")
            log_path = repo / ".factory" / "agent-logs" / f"{stamp}.jsonl"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if len(prompt) > self.settings.PROMPT_ARG_MAX_CHARS:
                cmd += ["Follow the instructions in the attached file exactly.",
                        f"--file={pfile}"]
            else:
                cmd.append(prompt)

            self._event("agent_started", task=task_id, stage=stage, agent=agent, tier=tier,
                        session=sid)
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=str(repo), env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=STREAM_LIMIT, **spawn_kwargs())
            tree = ProcessTree(proc)
            self.current_proc = proc
            self._current_tree = tree

            def handle(line: bytes) -> None:
                nonlocal sid, budget, step_text, last_text
                try:
                    ev = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    return
                if not isinstance(ev, dict):
                    return
                events.append(ev)
                sid = ev.get("sessionID") or ev.get("sessionId") or sid
                etype = ev.get("type", "")
                part = ev.get("part") or {}
                if etype == "step_start":
                    step_text = []
                elif etype == "text" and isinstance(part, dict):
                    step_text.append(part.get("text", ""))
                    last_text = step_text
                elif etype == "error" and BUDGET_CODE in json.dumps(ev):
                    budget = True
                self._event("agent_event", task=task_id, stage=stage,
                            **_summarize(etype, part, ev))

            async def pump_stdout() -> None:
                assert proc and proc.stdout
                with open(log_path, "ab") as agent_log:
                    while True:
                        line = await proc.stdout.readline()
                        if not line:
                            return
                        try:
                            agent_log.write(line)
                        except OSError:
                            pass
                        handle(line)

            async def pump_stderr() -> None:
                assert proc and proc.stderr
                while True:
                    chunk = await proc.stderr.read(8192)
                    if not chunk:
                        return
                    stderr_buf.extend(chunk)
                    if len(stderr_buf) > STDERR_TAIL * 2:
                        del stderr_buf[:-STDERR_TAIL]

            pumps = asyncio.gather(pump_stdout(), pump_stderr())
            try:
                # The deadline is on the process, not the pipes: a server the agent left
                # running may hold stdout open long after opencode itself exited.
                await asyncio.wait_for(proc.wait(), timeout=timeout_s)
            except asyncio.TimeoutError:
                timed_out = True
            try:
                await asyncio.wait_for(asyncio.shield(pumps), 3)
            except asyncio.TimeoutError:
                pass
            # Always reap the whole tree: on timeout, and also after a normal exit, so a
            # dev server or watcher the agent started cannot outlive the session.
            await tree.kill(grace_s=self.kill_grace_s if timed_out else 0)
            try:
                await asyncio.wait_for(pumps, 5)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pumps.cancel()
        except asyncio.CancelledError:
            cancelled = True
            if tree is not None:
                await asyncio.shield(tree.kill())
            raise
        finally:
            if tree is not None:
                tree.close()
            self.current_proc = None
            self._current_tree = None
            self.registry.revoke(key)
            shutil.rmtree(tmp, ignore_errors=True)
            if not budget:
                budget = any(BUDGET_CODE in json.dumps(e) for e in events if e.get("type") == "error")
            result = AgentResult(
                exit_code=(proc.returncode if proc and proc.returncode is not None else -1),
                timed_out=timed_out, budget_exhausted=budget, session_id=sid,
                final_text="".join(last_text), events=events,
                duration_s=round(time.monotonic() - started, 2),
                stderr_tail=bytes(stderr_buf[-STDERR_TAIL:]).decode("utf-8", "replace"),
                cancelled=cancelled)
            self._event("agent_finished", task=task_id, stage=stage, exit_code=result.exit_code,
                        timed_out=timed_out, budget_exhausted=budget, cancelled=cancelled,
                        session=sid, duration_s=result.duration_s,
                        reason=result.failure_reason)
        return result

    async def kill_current(self) -> None:
        if self._current_tree is not None:
            await self._current_tree.kill(grace_s=self.kill_grace_s)

    def _event(self, type_: str, **data) -> None:
        if self._emit:
            self._emit(Event(type=type_, data=data))


# ---- module-level entry point ---------------------------------------------------
_runner: AgentRunner | None = None


def configure(runner: AgentRunner | None) -> None:
    global _runner
    _runner = runner


def get_runner() -> AgentRunner:
    if _runner is None:
        raise RuntimeError("opencode_runner is not configured")
    return _runner


async def run_agent(prompt: str, *, agent: Literal["plan", "build"],
                    tier: Literal["coding", "fast"], repo: Path, task_id: str,
                    stage: str, timeout_s: int, optional: bool = False,
                    session_id: str | None = None, cr_task: bool = False) -> AgentResult:
    return await get_runner().run(prompt, agent=agent, tier=tier, repo=repo, task_id=task_id,
                                  stage=stage, timeout_s=timeout_s, optional=optional,
                                  session_id=session_id, cr_task=cr_task)


# ---- helpers --------------------------------------------------------------------
def _split_command(cmd: str) -> list[str]:
    """Split OPENCODE_BIN. On Windows, keep backslashes and strip surrounding quotes."""
    if not IS_WINDOWS:
        return shlex.split(cmd)
    return [p[1:-1] if len(p) > 1 and p[0] == p[-1] == '"' else p
            for p in shlex.split(cmd, posix=False)]


async def _capture(cmd: list[str], timeout: int) -> str:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            stdin=asyncio.subprocess.DEVNULL)
    except OSError:
        return ""
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return ""
    return out.decode("utf-8", "replace")


def _summarize(etype: str, part: dict, ev: dict) -> dict[str, Any]:
    """Small, UI-friendly view of one OpenCode event."""
    out: dict[str, Any] = {"type": etype}
    if not isinstance(part, dict):
        return out
    if etype == "text":
        out["text"] = (part.get("text") or "")[:300]
    elif etype == "tool_use":
        state = part.get("state") or {}
        out["tool"] = part.get("tool")
        out["status"] = state.get("status")
        inp = state.get("input") or {}
        out["target"] = str(inp.get("filePath") or inp.get("command") or inp.get("pattern") or "")[:200]
    elif etype == "step_finish":
        out["tokens"] = part.get("tokens")
        out["reason"] = part.get("reason")
    elif etype == "error":
        out["error"] = json.dumps(ev.get("error") or part)[:500]
    return out
