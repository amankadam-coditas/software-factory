"""FastAPI app: /v1 proxy routes, REST API, SSE events, static UI."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse

from pydantic import BaseModel

from .adapters.change_request import ChangeRequestQueue
from .config import Settings
from .models import Event, utcnow
from .proxy.ledger import Ledger
from .proxy.llm_proxy import KeyRegistry, ProxyService, build_router
from .state_store import StateStore

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = {"INCEPTION_SPEC.md", "ASSUMPTIONS.md", "TASKS.json", "REPO_MAP.md",
             "CONTRACT_TOKENS.json", "QA_REPORT.json", "COMPLIANCE_REPORT.json",
             "baseline.json", "state.json", "change_requests.json"}


class AnswerIn(BaseModel):
    response: str


class ChangeRequestIn(BaseModel):
    text: str
    operator_relayed: bool = True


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


def build_context(settings: Settings, factory_dir: Path, repo: Path | None = None) -> AppContext:
    factory_dir = Path(factory_dir)
    factory_dir.mkdir(parents=True, exist_ok=True)
    store = StateStore(factory_dir)
    ledger = Ledger(factory_dir / "ledger.jsonl")
    proxy = ProxyService(settings, ledger, KeyRegistry(), emit=store.emit_nowait)
    crs = ChangeRequestQueue(factory_dir, emit=store.emit_nowait, poll_url=settings.CR_POLL_URL)
    return AppContext(settings=settings, factory_dir=factory_dir, store=store, ledger=ledger,
                      proxy=proxy, repo=repo, extras={"crs": crs})


def bind_repo(ctx: AppContext, repo: Path) -> None:
    """Point a server that started without a repo at `repo/.factory` (state, events, ledger,
    change requests), so a run started from the UI lives where `resume` expects it."""
    factory_dir = Path(repo) / ".factory"
    factory_dir.mkdir(parents=True, exist_ok=True)
    ctx.repo, ctx.factory_dir = Path(repo), factory_dir
    ctx.store = StateStore(factory_dir)
    ctx.ledger = Ledger(factory_dir / "ledger.jsonl")
    ctx.proxy.ledger = ctx.ledger
    ctx.proxy.emit = ctx.store.emit_nowait
    ctx.extras["crs"] = ChangeRequestQueue(factory_dir, emit=ctx.store.emit_nowait,
                                           poll_url=ctx.settings.CR_POLL_URL)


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
        data["telemetry"] = {"configured": bool(s.TELEMETRY_URL),
                             "last_status": getattr(tel, "last_status", None),
                             "last_sent_at": getattr(tel, "last_sent_at", None)}
        mgr = ctx.extras.get("escalations")
        data["escalations"] = [json.loads(e.model_dump_json()) for e in mgr.pending()] if mgr else []
        data["running"] = run_active(ctx)
        data["repo_bound"] = ctx.repo is not None
        return data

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
            if prev and prev.stage not in ("DONE", "FAILED") and not prev.finished:
                raise HTTPException(409, "an unfinished run exists; use `run_factory.py resume`")
        if ctx.repo is None:
            bind_repo(ctx, repo)
        if body.dark is not None:
            ctx.settings.DARK_FACTORY_MODE = body.dark
        orch = build_orchestrator(ctx, listen=body.listen)

        async def _go() -> None:
            try:
                await orch.run(body.feature)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - surface to the UI instead of dying silently
                ctx.store.emit_nowait(Event(type="error", data={
                    "where": "run", "message": f"{type(e).__name__}: {e}"}))

        ctx.extras["run_task"] = asyncio.create_task(_go())
        return {"started": True, "repo": str(repo)}

    @app.get("/")
    async def index() -> Any:
        page = ROOT / "frontend" / "index.html"
        if page.exists():
            return FileResponse(page)
        return PlainTextResponse("ForgeLine is running. The control room UI arrives in M7.")

    return app
