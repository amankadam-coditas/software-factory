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


def create_app(ctx: AppContext) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        await ctx.proxy.aclose()

    app = FastAPI(title="ForgeLine", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.ctx = ctx
    app.include_router(build_router(ctx.proxy))

    @app.get("/api/state")
    async def get_state() -> Any:
        st = ctx.store.load()
        if st is None:
            return {"stage": "IDLE"}
        data = json.loads(st.model_dump_json())
        totals = ctx.ledger.totals()
        data["ledger"] = json.loads(totals.model_dump_json())
        data["ledger"]["total_tokens"] = totals.total_tokens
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

    @app.get("/")
    async def index() -> Any:
        page = ROOT / "frontend" / "index.html"
        if page.exists():
            return FileResponse(page)
        return PlainTextResponse("ForgeLine is running. The control room UI arrives in M7.")

    return app
