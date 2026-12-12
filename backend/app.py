"""FastAPI app: /v1 proxy routes, REST API, SSE events, static UI."""
from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel

from .adapters.change_request import ChangeRequestQueue
from .config import Settings
from .models import Event, utcnow
from .projects import (ProjectRegistry, describe, pick_folder, project_id, repo_name_from_url,
                       valid_clone_url, validate_repo)
from .adapters.telemetry import TelemetryReporter, status_text
from .proxy.ledger import Ledger
from .history import read_history, read_usage
from .proxy.llm_proxy import KeyRegistry, ProxyService, build_router
from .state_store import StateStore

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = {"INCEPTION_SPEC.md", "ASSUMPTIONS.md", "TASKS.json", "REPO_MAP.md",
             "CONTRACT_TOKENS.json", "QA_REPORT.json", "COMPLIANCE_REPORT.json",
             "baseline.json", "state.json", "change_requests.json"}


_SHA = re.compile(r"[0-9a-f]{7,40}")
TASK_EVENTS_MAX = 500


def _task_events(path: Path, task_id: str) -> list[dict[str, Any]]:
    """The last TASK_EVENTS_MAX events that name `task_id`, oldest first."""
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if f'"{task_id}"' not in line:      # cheap prefilter before parsing
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if isinstance(ev.get("data"), dict) and ev["data"].get("task") == task_id:
                out.append(ev)
    return out[-TASK_EVENTS_MAX:]


LAST_EVENT_WINDOW = 512 * 1024


def _last_event(path: Path, type_: str) -> dict[str, Any] | None:
    """The newest event of `type_` in the last LAST_EVENT_WINDOW bytes of events.jsonl."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - LAST_EVENT_WINDOW))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    needle = f'"type":"{type_}"'
    for line in reversed(tail.splitlines()):
        if needle not in line.replace(" ", ""):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == type_:
            return ev
    return None


async def _git_out(repo: Path, *args: str) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(repo), *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode("utf-8", errors="replace")


class AnswerIn(BaseModel):
    response: str


class ChangeRequestIn(BaseModel):
    text: str
    operator_relayed: bool = True


class DocIn(BaseModel):
    name: str = ""
    data_base64: str


class ProjectIn(BaseModel):
    path: str


class PickIn(BaseModel):
    kind: str = "repo"             # "repo": must be a git repo; "folder": any folder (clone target)


class CloneIn(BaseModel):
    url: str
    parent: str | None = None      # folder to clone into; defaults to ~/forgeline-projects


class PreflightIn(BaseModel):
    project_id: str | None = None


class RunIn(BaseModel):
    feature: str
    repo: str | None = None
    dark: bool | None = None
    listen: bool = True


@dataclass
class AppContext:
    settings: Settings
    factory_dir: Path
    store: StateStore
    ledger: Ledger
    proxy: ProxyService
    repo: Path | None = None
    extras: dict[str, Any] = field(default_factory=dict)   # orchestrator, git, crs ...


def _run_since(store: StateStore) -> Any:
    """When the project's current run began: its spend is what the budget and UI count."""
    st = store.load()
    return st.started_at if st is not None else None


def build_context(settings: Settings, factory_dir: Path, repo: Path | None = None,
                  projects_file: Path | None = None) -> AppContext:
    factory_dir = Path(factory_dir)
    factory_dir.mkdir(parents=True, exist_ok=True)
    store = StateStore(factory_dir)
    ledger = Ledger(factory_dir / "ledger.jsonl", since=_run_since(store))
    proxy = ProxyService(settings, ledger, KeyRegistry(), emit=store.emit_nowait)
    crs = ChangeRequestQueue(factory_dir, emit=store.emit_nowait, poll_url=settings.CR_POLL_URL)
    return AppContext(settings=settings, factory_dir=factory_dir, store=store, ledger=ledger,
                      proxy=proxy, repo=repo,
                      extras={"crs": crs, "projects": ProjectRegistry(projects_file)})


def bind_repo(ctx: AppContext, repo: Path) -> None:
    """Point a server that started without a repo at `repo/.factory` (state, events, ledger,
    change requests), so a run started from the UI lives where `resume` expects it."""
    factory_dir = Path(repo) / ".factory"
    factory_dir.mkdir(parents=True, exist_ok=True)
    ctx.repo, ctx.factory_dir = Path(repo), factory_dir
    ctx.store = StateStore(factory_dir)
    ctx.ledger = Ledger(factory_dir / "ledger.jsonl", since=_run_since(ctx.store))
    ctx.proxy.ledger = ctx.ledger
    ctx.proxy.emit = ctx.store.emit_nowait
    ctx.extras["crs"] = ChangeRequestQueue(factory_dir, emit=ctx.store.emit_nowait,
                                           poll_url=ctx.settings.CR_POLL_URL)


_RUN_EXTRAS = ("git", "orchestrator", "runner", "governor", "escalations", "telemetry", "run_task")


def switch_repo(ctx: AppContext, repo: Path) -> None:
    """Make `repo` the active project. Only valid while no run is active."""
    bind_repo(ctx, repo)
    for k in _RUN_EXTRAS:
        ctx.extras.pop(k, None)


def _harness_info(s: Settings, runner: Any) -> dict[str, Any]:
    """The coding harness the agents run in. Cheap: never spawns a process."""
    caps = getattr(runner, "_caps", None) or {}
    pinned = s.OPENCODE_VERSION.strip()
    return {"name": "OpenCode",
            "version": caps.get("version") or pinned or None,
            "version_source": "detected" if caps.get("version") else "pinned" if pinned else None,
            "custom_bin": bool(s.OPENCODE_BIN.strip()),
            "model": s.MODEL_CODING_PRIMARY or None,
            "fast_model": s.MODEL_FAST or None,
            "fallbacks": len(s.coding_chain[1:])}


ENDED = ("DONE", "FAILED")


def fresh_crs(ctx: AppContext) -> None:
    """A new queue (reloaded from change_requests.json) for a new orchestrator, so a stopped
    orchestrator's change-request listener can never checkpoint its stale state again."""
    ctx.extras["crs"] = ChangeRequestQueue(ctx.factory_dir, emit=ctx.store.emit_nowait,
                                           poll_url=ctx.settings.CR_POLL_URL)


def launch(ctx: AppContext, coro: Any) -> None:
    """Run the orchestrator in the background; a crash is reported to the UI, not lost."""
    async def _go() -> None:
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - surface to the UI instead of dying silently
            ctx.store.emit_nowait(Event(type="error", data={
                "where": "run", "message": f"{type(e).__name__}: {e}"}))

    ctx.extras["run_task"] = asyncio.create_task(_go())


def run_active(ctx: AppContext) -> bool:
    task = ctx.extras.get("run_task")
    if task is not None and not task.done():
        return True
    # A run started by `run_factory.py run/resume` owns the process.
    return ctx.extras.get("run_owner") == "cli"


def create_app(ctx: AppContext) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        task = ctx.extras.get("run_task")
        if task is not None and not task.done():
            orch = ctx.extras.get("orchestrator")
            if orch is not None:
                await orch.shutdown()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await ctx.proxy.aclose()

    app = FastAPI(title="ForgeLine", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.ctx = ctx
    app.include_router(build_router(ctx.proxy))

    @app.get("/api/state")
    async def get_state() -> Any:
        st = ctx.store.load()
        data: dict[str, Any] = {"stage": "IDLE"} if st is None else json.loads(st.model_dump_json())
        totals = ctx.ledger.totals()
        data["ledger"] = json.loads(totals.model_dump_json())
        data["ledger"]["total_tokens"] = totals.total_tokens
        project = ctx.ledger.project_totals()      # every run of this project, for context
        data["ledger"]["project_cost_usd"] = project.cost_usd
        data["ledger"]["project_calls"] = project.calls
        s = ctx.settings
        gov = ctx.extras.get("governor")
        freeze = s.CODE_FREEZE_AT
        data["deadline"] = {
            "phase": gov.phase().value if gov else data.get("deadline_phase", "NORMAL"),
            "seconds_to_freeze": gov.seconds_to_freeze() if gov else
            (int((freeze - utcnow()).total_seconds()) if freeze else None),
            "freeze_at": freeze.isoformat() if freeze else None}
        data["budget"] = {"max_usd": s.MAX_RUN_BUDGET_USD, "reserve_usd": s.RESERVE_FOR_CR_USD}
        tel = ctx.extras.get("telemetry")
        # The status block exactly as the factory reports it (same code as telemetry).
        data["status_text"] = None
        if st is not None:
            try:
                rep = tel if isinstance(tel, TelemetryReporter) else TelemetryReporter(
                    s, ctx.factory_dir, None, ctx.ledger, lambda: st, governor=gov)
                data["status_text"] = status_text(rep.snapshot(st))
            except Exception:  # noqa: BLE001 - the state endpoint must not fail on this
                pass
        data["telemetry"] = {"configured": bool(s.TELEMETRY_URL),
                             "last_status": getattr(tel, "last_status", None),
                             "last_sent_at": getattr(tel, "last_sent_at", None)}
        mgr = ctx.extras.get("escalations")
        data["escalations"] = [json.loads(e.model_dump_json()) for e in mgr.pending()] if mgr else []
        data["running"] = run_active(ctx)
        # Stopped (from the UI, Ctrl+C or a server restart) before the run ended: can continue.
        data["resumable"] = (st is not None and not data["running"] and ctx.repo is not None
                             and st.stage not in ENDED)
        data["stoppable"] = data["running"] and ctx.extras.get("run_owner") != "cli"
        data["repo_bound"] = ctx.repo is not None
        data["harness"] = _harness_info(s, ctx.extras.get("runner"))
        data["defaults"] = {"dark": s.DARK_FACTORY_MODE}
        # Lets the UI tell "no tests ran yet" (or "no runnable tests") from a real 0.
        last = await asyncio.to_thread(_last_event, ctx.store.events_path, "test_run")
        data["tests_last_run"] = None if last is None else {"ts": last.get("ts"), **(last.get("data") or {})}
        return data

    def registry() -> ProjectRegistry:
        return ctx.extras["projects"]

    async def _list_projects() -> dict[str, Any]:
        active = str(Path(ctx.repo).resolve()) if ctx.repo is not None else None
        items = await asyncio.gather(*(asyncio.to_thread(describe, p, ctx.settings.GIT_REMOTE)
                                       for p in registry().list()))
        for i in items:
            i["active"] = i["path"] == active
        return {"active": active, "running": run_active(ctx), "projects": items}

    @app.get("/api/projects")
    async def list_projects() -> Any:
        return await _list_projects()

    @app.post("/api/projects", status_code=201)
    async def add_project(body: ProjectIn) -> Any:
        v = await asyncio.to_thread(validate_repo, body.path)
        if not v["valid"]:
            raise HTTPException(422, v["reason"])
        repo = Path(v["path"])
        p = registry().add(repo)
        return {"id": p.id, "name": p.name, "path": p.path}

    @app.post("/api/projects/validate")
    async def validate_project(body: ProjectIn) -> Any:
        return await asyncio.to_thread(validate_repo, body.path)

    @app.post("/api/fs/pick")
    async def pick(body: PickIn) -> Any:
        """Open the OS folder dialog on this machine; a chosen git folder is validated too."""
        title = "Select a git repository folder" if body.kind == "repo" else "Select a folder"
        try:
            chosen = await asyncio.to_thread(pick_folder, title)
        except RuntimeError as e:
            raise HTTPException(501, str(e))
        if chosen is None:
            return {"cancelled": True, "path": None, "validation": None}
        validation = await asyncio.to_thread(validate_repo, chosen) if body.kind == "repo" else None
        return {"cancelled": False, "path": chosen, "validation": validation}

    @app.post("/api/projects/clone", status_code=201)
    async def clone_project(body: CloneIn) -> Any:
        url = body.url.strip()
        if not valid_clone_url(url):
            raise HTTPException(422, "enter a git URL (https://, ssh://, git@host:path or file://)")
        parent = Path(body.parent).expanduser() if body.parent else Path.home() / "forgeline-projects"
        dest = parent / repo_name_from_url(url)
        if (dest / ".git").exists():
            p = registry().add(dest)            # already cloned: just register it
            return {"id": p.id, "name": p.name, "path": p.path, "cloned": False}
        if dest.exists() and any(dest.iterdir()):
            raise HTTPException(409, f"{dest} already exists and is not a git repository")
        parent.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}     # never hang on a credential prompt
        proc = await asyncio.create_subprocess_exec(
            "git", "clone", "--", url, str(dest), env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
        except asyncio.TimeoutError:
            proc.kill()
            raise HTTPException(504, "git clone timed out after 5 minutes")
        if proc.returncode != 0:
            raise HTTPException(422, "git clone failed: " + out.decode(errors="replace").strip()[-400:])
        p = registry().add(dest)
        return {"id": p.id, "name": p.name, "path": p.path, "cloned": True}

    @app.delete("/api/projects/{pid}")
    async def remove_project(pid: str) -> Any:
        p = registry().get(pid)
        if p is None:
            raise HTTPException(404, "no such project")
        if ctx.repo is not None and project_id(Path(ctx.repo).resolve()) == pid and run_active(ctx):
            raise HTTPException(409, "a run is active in this project")
        registry().remove(pid)
        return {"ok": True}

    @app.post("/api/projects/{pid}/select")
    async def select_project(pid: str) -> Any:
        p = registry().get(pid)
        if p is None:
            raise HTTPException(404, "no such project")
        if run_active(ctx):
            raise HTTPException(409, "a run is active; wait for it to finish before switching project")
        repo = Path(p.path)
        if not (repo / ".git").exists():
            raise HTTPException(422, f"{repo} is no longer a git repository")
        if ctx.repo is None or Path(ctx.repo).resolve() != repo.resolve():
            switch_repo(ctx, repo)
        return {"active": str(repo.resolve())}

    @app.post("/api/preflight")
    async def run_preflight_checks(body: PreflightIn | None = None) -> Any:
        from . import preflight

        pid = body.project_id if body else None
        if pid:
            p = registry().get(pid)
            if p is None:
                raise HTTPException(404, "no such project")
            repo = Path(p.path)
        elif ctx.repo is not None:
            repo = Path(ctx.repo)
        else:
            raise HTTPException(422, "select a project first")
        if not (repo / ".git").exists():
            raise HTTPException(422, f"{repo} is not a git repository")
        checks = await preflight.run_preflight(ctx.settings, repo)
        return {"repo": str(repo.resolve()), "ok": all(c.ok for c in checks), "checks": [c.__dict__ for c in checks]}

    @app.get("/api/events")
    async def events() -> StreamingResponse:
        sub = ctx.store.subscribe(replay=True)

        async def gen():
            yield ": connected\n\n"
            nxt: asyncio.Future | None = None
            try:
                while True:
                    # Never cancel `anext` on a timeout: that would close the subscription.
                    if nxt is None:
                        nxt = asyncio.ensure_future(anext(sub))
                    done, _ = await asyncio.wait({nxt}, timeout=15)
                    if not done:
                        yield ": keep-alive\n\n"
                        continue
                    fut, nxt = nxt, None
                    try:
                        ev = fut.result()
                    except StopAsyncIteration:
                        return
                    yield f"event: {ev.type}\ndata: {ev.model_dump_json()}\n\n"
            finally:
                if nxt is not None:
                    nxt.cancel()

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    @app.get("/api/artifacts/{name}")
    async def artifact(name: str) -> PlainTextResponse:
        if name not in ARTIFACTS:
            raise HTTPException(404, "unknown artifact")
        p = ctx.factory_dir / name
        if not p.exists():
            raise HTTPException(404, "not written yet")
        return PlainTextResponse(p.read_text(encoding="utf-8"))

    @app.get("/api/diff")
    async def diff() -> PlainTextResponse:
        git = ctx.extras.get("git")
        st = ctx.store.load()
        if git is None or st is None or not st.base_commit_sha:
            return PlainTextResponse("")
        return PlainTextResponse(await git.diff(st.base_commit_sha))

    @app.get("/api/tasks/{task_id}")
    async def task_detail(task_id: str) -> Any:
        """One task with its LLM usage, its own events (from events.jsonl, not just the replay
        window) and its changes: the commit's patch once committed, else the work in progress."""
        st = ctx.store.load()
        task = st.task(task_id) if st else None
        if task is None:
            raise HTTPException(404, "unknown task")
        usage = ctx.ledger.task_usage(task_id)
        events = await asyncio.to_thread(_task_events, ctx.store.events_path, task_id)
        diff, diff_kind = "", None
        repo = ctx.repo
        if task.commit_sha and repo is not None and _SHA.fullmatch(task.commit_sha):
            code, out = await _git_out(repo, "show", "--no-color", "--format=", task.commit_sha)
            if code == 0:
                diff, diff_kind = out, "commit"
        elif task.base_sha and st.current_task_id == task_id and _SHA.fullmatch(task.base_sha):
            git = ctx.extras.get("git")
            if git is not None:
                diff = await git.diff(task.base_sha)
            elif repo is not None:
                diff = (await _git_out(repo, "diff", "--no-color", task.base_sha))[1]
            diff_kind = "working"
        return {"task": json.loads(task.model_dump_json()),
                "usage": {**json.loads(usage.model_dump_json()), "total_tokens": usage.total_tokens},
                "events": events, "diff": diff, "diff_kind": diff_kind}

    @app.get("/api/history")
    async def history() -> Any:
        """Every run of the active project, newest first, with cost, outcome and model spend."""
        return await asyncio.to_thread(read_history, ctx.factory_dir, ctx.store.load(),
                                       run_active(ctx))

    @app.get("/api/usage")
    async def usage(run: str | None = None) -> Any:
        """Spend per model and failover routes: one run (`?run=<id>` or `current`), else all."""
        return await asyncio.to_thread(read_usage, ctx.factory_dir, run, ctx.store.load())

    @app.post("/api/extract-text")
    async def extract_doc_text(body: DocIn) -> Any:
        """A loaded file (PDF or text) as plain text, for the operator to check and send."""
        import base64
        import binascii
        from .adapters.doc_text import DocTextError, extract_text
        try:
            data = base64.b64decode(body.data_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "data_base64 is not base64")
        if len(data) > ctx.settings.DOC_MAX_BYTES:
            raise HTTPException(413, f"file is over {ctx.settings.DOC_MAX_BYTES} bytes")
        try:
            text = await asyncio.to_thread(extract_text, body.name, data,
                                           ctx.settings.DOC_MAX_CHARS)
        except DocTextError as e:
            raise HTTPException(422, str(e))
        return {"text": text, "chars": len(text)}

    @app.post("/api/change-request")
    async def change_request(body: ChangeRequestIn) -> Any:
        crs: ChangeRequestQueue = ctx.extras["crs"]
        if not body.text.strip():
            raise HTTPException(422, "empty change request")
        cr = await crs.submit(body.text, "http", operator_relayed=body.operator_relayed)
        return json.loads(cr.model_dump_json())

    @app.post("/api/escalations/{escalation_id}/answer")
    async def answer_escalation(escalation_id: str, body: AnswerIn) -> Any:
        mgr = ctx.extras.get("escalations")
        if mgr is None:
            raise HTTPException(404, "no escalation manager")
        try:
            mgr.answer(escalation_id, body.response)
        except KeyError:
            raise HTTPException(404, "no such open escalation")
        return {"ok": True}

    @app.get("/api/escalations")
    async def escalations() -> Any:
        mgr = ctx.extras.get("escalations")
        return [json.loads(e.model_dump_json()) for e in mgr.pending()] if mgr else []

    @app.post("/api/run", status_code=202)
    async def start_run(body: RunIn) -> Any:
        from .core.orchestrator import build_orchestrator

        if run_active(ctx):
            raise HTTPException(409, "a run is already active")
        if not body.feature.strip():
            raise HTTPException(422, "empty feature request")
        if body.repo:
            repo = Path(body.repo).expanduser().resolve()
            if ctx.repo is not None and repo != Path(ctx.repo).resolve():
                raise HTTPException(409, f"this server is bound to {ctx.repo}")
        elif ctx.repo is not None:
            repo = Path(ctx.repo).resolve()
        else:
            raise HTTPException(422, "repo is required")
        if not (repo / ".git").exists():
            raise HTTPException(422, f"{repo} is not a git repository")
        if ctx.store.load() is not None and ctx.repo is not None:
            prev = ctx.store.load()
            if prev and prev.stage not in ENDED and not prev.finished:
                raise HTTPException(409, "an unfinished run exists; resume it instead")
        if ctx.repo is None:
            bind_repo(ctx, repo)
        registry().add(repo)
        if body.dark is not None:
            ctx.settings.DARK_FACTORY_MODE = body.dark
        fresh_crs(ctx)
        orch = build_orchestrator(ctx, listen=body.listen)
        launch(ctx, orch.run(body.feature))
        return {"started": True, "repo": str(repo)}

    @app.post("/api/run/stop")
    async def stop_run() -> Any:
        """Stop the run this server owns. The agent is killed and state is checkpointed; the
        task that was running restarts from its base commit on resume."""
        if ctx.extras.get("run_owner") == "cli":
            raise HTTPException(409, "this run belongs to the `run_factory.py` process; stop it there")
        task = ctx.extras.get("run_task")
        if task is None or task.done():
            raise HTTPException(409, "no run is active")
        orch = ctx.extras.get("orchestrator")
        if orch is not None:
            await orch.shutdown()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        st = ctx.store.load()
        ctx.store.emit_nowait(Event(type="run_stopped", data={
            "stage": st.stage if st else None, "task": st.current_task_id if st else None}))
        return {"stopped": True, "stage": st.stage if st else None}

    @app.post("/api/run/resume", status_code=202)
    async def resume_run() -> Any:
        from .core.orchestrator import build_orchestrator

        if run_active(ctx):
            raise HTTPException(409, "a run is already active")
        if ctx.repo is None:
            raise HTTPException(422, "select a project first")
        st = ctx.store.load()
        if st is None:
            raise HTTPException(409, "there is no run to resume in this project")
        if st.stage in ENDED:
            raise HTTPException(409, f"the run already ended ({st.stage}); start a new one")
        fresh_crs(ctx)
        orch = build_orchestrator(ctx, listen=True)
        launch(ctx, orch.resume())
        return {"resumed": True, "stage": st.stage}

    dist = ROOT / "frontend" / "dist"
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="ui-assets")

    @app.get("/")
    async def index() -> Any:
        page = dist / "index.html"
        if page.exists():
            return FileResponse(page)
        return HTMLResponse(
            "<!DOCTYPE html><html><head><title>ForgeLine control room</title></head><body "
            "style=\"font-family:system-ui;padding:2rem\"><h1>ForgeLine control room</h1>"
            "<p>The UI is not built yet. Run <code>npm install &amp;&amp; npm run build</code> "
            "in <code>frontend/</code>.</p></body></html>")

    return app
