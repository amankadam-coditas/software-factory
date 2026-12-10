"""OpenAI-compatible proxy: every model call goes through here so the factory can
attribute, cap, meter, throttle and fail over calls."""
from __future__ import annotations

import asyncio
import json
import random
import secrets
import threading
import time
from typing import Any, Callable, Literal

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ..config import Settings
from ..models import Event, KeyInfo, LedgerEntry
from .ledger import Ledger

RETRYABLE_STATUS = {429, 502, 503, 504}
BUDGET_CODE = "forgeline_budget_exhausted"

EmitFn = Callable[[Event], None]


class KeyRegistry:
    def __init__(self) -> None:
        self._keys: dict[str, KeyInfo] = {}
        self._usage: dict[str, dict[str, int]] = {}
        self._lock = threading.Lock()

    def issue(self, task_id: str, stage: str, tier: Literal["coding", "fast"],
              optional: bool = False, cr_task: bool = False) -> str:
        key = f"fl-{task_id}-{secrets.token_hex(6)}"
        with self._lock:
            self._keys[key] = KeyInfo(key=key, task_id=task_id, stage=stage, tier=tier,
                                      optional=optional, cr_task=cr_task)
            self._usage[key] = {"turns": 0, "tokens": 0}
        return key

    def revoke(self, key: str) -> None:
        with self._lock:
            if key in self._keys:
                self._keys[key].revoked = True

    def lookup(self, key: str) -> KeyInfo | None:
        info = self._keys.get(key)
        if info is None or info.revoked:
            return None
        return info

    def pin(self, key: str, model: str) -> None:
        with self._lock:
            if key in self._keys:
                self._keys[key].pinned_model = model

    def usage(self, key: str) -> dict[str, int]:
        return dict(self._usage.get(key, {"turns": 0, "tokens": 0}))

    def add_usage(self, key: str, turns: int = 0, tokens: int = 0) -> None:
        with self._lock:
            u = self._usage.setdefault(key, {"turns": 0, "tokens": 0})
            u["turns"] += turns
            u["tokens"] += tokens

    def active_model(self) -> str | None:
        pinned = [k.pinned_model for k in self._keys.values() if k.pinned_model and not k.revoked]
        return pinned[-1] if pinned else None


class Throttle:
    """Global request spacing: at most `rpm` request starts per minute. Waits, never fails."""

    def __init__(self, rpm: int) -> None:
        self.interval = 60.0 / rpm if rpm > 0 else 0.0
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        if self.interval <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            wait = self._next - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            self._next = max(now, self._next) + self.interval


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status,
                        content={"error": {"code": code, "message": message, "type": code}})


def _parse_usage(usage: dict[str, Any] | None) -> tuple[int, int, int, float | None]:
    if not usage:
        return 0, 0, 0, None
    pt = int(usage.get("prompt_tokens") or 0)
    ct = int(usage.get("completion_tokens") or 0)
    details = usage.get("prompt_tokens_details") or {}
    cached = int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
    cost = usage.get("cost")
    return pt, ct, cached, float(cost) if isinstance(cost, (int, float)) else None


class ProxyService:
    def __init__(self, settings: Settings, ledger: Ledger, registry: KeyRegistry | None = None,
                 emit: EmitFn | None = None, client: httpx.AsyncClient | None = None,
                 backoff_base: float = 0.5) -> None:
        self.settings = settings
        self.ledger = ledger
        self.registry = registry or KeyRegistry()
        self.emit = emit or (lambda e: None)
        self.throttle = Throttle(settings.UPSTREAM_RPM)
        self.backoff_base = backoff_base
        self._client = client

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.settings.UPSTREAM_TIMEOUT_SEC, connect=20.0))
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    # ---- helpers -------------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if self.settings.UPSTREAM_API_KEY:
            h["Authorization"] = f"Bearer {self.settings.UPSTREAM_API_KEY}"
        h.update(self.settings.UPSTREAM_EXTRA_HEADERS or {})
        return h

    def _cost(self, model: str, pt: int, ct: int, upstream_cost: float | None) -> tuple[float, str]:
        if upstream_cost is not None:
            return upstream_cost, "upstream"
        price = (self.settings.MODEL_PRICES or {}).get(model)
        if price and len(price) >= 2:
            return (pt * price[0] + ct * price[1]) / 1_000_000, "price_table"
        return 0.0, "none"

    def _check_caps(self, info: KeyInfo) -> str | None:
        s = self.settings
        usage = self.registry.usage(info.key)
        if usage["turns"] >= s.MAX_TURNS_PER_TASK:
            return f"turn cap reached ({usage['turns']}/{s.MAX_TURNS_PER_TASK})"
        if usage["tokens"] >= s.MAX_TOKENS_PER_TASK:
            return f"token cap reached ({usage['tokens']}/{s.MAX_TOKENS_PER_TASK})"
        spend = self.ledger.totals().cost_usd
        if spend >= s.MAX_RUN_BUDGET_USD and not info.cr_task:
            return f"run budget exhausted (${spend:.3f})"
        if info.optional and spend >= s.MAX_RUN_BUDGET_USD - s.RESERVE_FOR_CR_USD:
            return f"credit reserve protected (${spend:.3f})"
        return None

    def _budget_error(self, info: KeyInfo, reason: str) -> JSONResponse:
        self.emit(Event(type="budget_exhausted",
                        data={"task": info.task_id, "stage": info.stage, "reason": reason}))
        return _error(400, BUDGET_CODE, f"ForgeLine budget exhausted: {reason}")

    def _chain(self, info: KeyInfo) -> list[str]:
        chain = self.settings.chain_for(info.tier)
        if info.pinned_model and info.pinned_model in chain:
            i = chain.index(info.pinned_model)
            chain = chain[i:] + chain[:i]
        elif info.pinned_model:
            chain = [info.pinned_model] + chain
        return chain

    async def _backoff(self, attempt: int, resp: httpx.Response | None) -> None:
        delay = self.backoff_base * (2 ** attempt) * (0.5 + random.random())
        if resp is not None:
            ra = resp.headers.get("retry-after")
            if ra and ra.replace(".", "", 1).isdigit():
                delay = max(delay, min(float(ra), 10.0))
        await asyncio.sleep(min(delay, 15.0))

    def _record(self, info: KeyInfo, model: str, *, pt: int, ct: int, cached: int,
                upstream_cost: float | None, estimated: bool, started: float, status: int,
                stream: bool, failovers: int, error: str | None) -> None:
        cost, source = self._cost(model, pt, ct, upstream_cost)
        if estimated and source == "none":
            source = "estimate"
        latency = int((time.monotonic() - started) * 1000)
        entry = LedgerEntry(key=info.key, task_id=info.task_id, stage=info.stage,
                            tier=info.tier, model=model, prompt_tokens=pt,
                            completion_tokens=ct, cached_tokens=cached, cost_usd=cost,
                            cost_source=source, latency_ms=latency, status=status,
                            stream=stream, failovers=failovers, error=error)
        self.ledger.record(entry)
        self.registry.add_usage(info.key, turns=1, tokens=pt + ct)
        self.emit(Event(type="llm_call", data={
            "task": info.task_id, "stage": info.stage, "model": model,
            "prompt_tokens": pt, "completion_tokens": ct, "cost_usd": round(cost, 6),
            "latency_ms": latency, "status": status, "stream": stream,
            "failovers": failovers, "error": error}))

    # ---- main entry ------------------------------------------------------------
    async def chat_completions(self, request: Request) -> Response:
        auth = request.headers.get("authorization", "")
        key = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        info = self.registry.lookup(key)
        if info is None:
            return _error(401, "invalid_api_key", "Unknown or revoked ForgeLine key")
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return _error(400, "invalid_request", "Body must be JSON")
        reason = self._check_caps(info)
        if reason:
            return self._budget_error(info, reason)

        chain = self._chain(info)
        if not chain:
            return _error(500, "no_models", f"No upstream model configured for tier {info.tier}")
        stream = bool(body.get("stream"))
        if stream:
            so = dict(body.get("stream_options") or {})
            so["include_usage"] = True
            body["stream_options"] = so
        prompt_chars = len(json.dumps(body.get("messages", []), ensure_ascii=False))

        started = time.monotonic()
        failovers = 0
        last_status, last_body, last_err = 502, b"", "no attempt"
        url = self.settings.UPSTREAM_BASE_URL.rstrip("/") + "/chat/completions"
        max_retries = max(0, self.settings.MAX_RETRIES_BEFORE_FALLBACK)

        for mi, model in enumerate(chain):
            if mi > 0:
                failovers += 1
                self.emit(Event(type="failover", data={"task": info.task_id, "from": chain[mi - 1],
                                                       "to": model, "status": last_status}))
            self.registry.pin(info.key, model)
            payload = dict(body, model=model)
            dropped_stream_options = False
            attempt = 0
            while attempt <= max_retries:
                await self.throttle.acquire()
                resp: httpx.Response | None = None
                try:
                    req = self.client.build_request("POST", url, json=payload,
                                                    headers=self._headers())
                    resp = await self.client.send(req, stream=True)
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout,
                        httpx.RemoteProtocolError, httpx.PoolTimeout) as exc:
                    last_status, last_body, last_err = 502, b"", f"{type(exc).__name__}: {exc}"
                    attempt += 1
                    if attempt <= max_retries:
                        await self._backoff(attempt - 1, None)
                    continue

                if resp.status_code in RETRYABLE_STATUS:
                    last_body = await resp.aread()
                    last_status, last_err = resp.status_code, f"upstream {resp.status_code}"
                    await resp.aclose()
                    attempt += 1
                    if attempt <= max_retries:
                        await self._backoff(attempt - 1, resp)
                    continue

                if (resp.status_code == 400 and stream and not dropped_stream_options
                        and "stream_options" in payload):
                    err_body = await resp.aread()
                    await resp.aclose()
                    if b"stream_options" in err_body or b"include_usage" in err_body:
                        payload = {k: v for k, v in payload.items() if k != "stream_options"}
                        dropped_stream_options = True
                        continue
                    return self._finish_error(info, model, err_body, 400, resp, started,
                                              stream, failovers)

                if resp.status_code >= 400:
                    err_body = await resp.aread()
                    await resp.aclose()
                    return self._finish_error(info, model, err_body, resp.status_code, resp,
                                              started, stream, failovers)

                if stream:
                    return self._stream_response(info, model, resp, started, failovers,
                                                 prompt_chars)
                return await self._plain_response(info, model, resp, started, failovers,
                                                  prompt_chars)

        # Every model in the chain failed before the first byte.
        self._record(info, chain[-1], pt=0, ct=0, cached=0, upstream_cost=None, estimated=False,
                     started=started, status=last_status, stream=stream, failovers=failovers,
                     error=last_err)
        if last_body:
            return Response(content=last_body, status_code=last_status,
                            media_type="application/json")
        return _error(last_status, "upstream_unavailable", last_err)

    def _finish_error(self, info: KeyInfo, model: str, body: bytes, status: int,
                      resp: httpx.Response, started: float, stream: bool,
                      failovers: int) -> Response:
        self._record(info, model, pt=0, ct=0, cached=0, upstream_cost=None, estimated=False,
                     started=started, status=status, stream=stream, failovers=failovers,
                     error=body[:300].decode("utf-8", "replace"))
        return Response(content=body, status_code=status,
                        media_type=resp.headers.get("content-type", "application/json"))

    async def _plain_response(self, info: KeyInfo, model: str, resp: httpx.Response,
                              started: float, failovers: int, prompt_chars: int) -> Response:
        try:
            content = await resp.aread()
        finally:
            await resp.aclose()
        usage = None
        try:
            usage = json.loads(content).get("usage")
        except (ValueError, AttributeError):
            pass
        pt, ct, cached, cost = _parse_usage(usage)
        estimated = usage is None
        if estimated:
            pt, ct = prompt_chars // 4, len(content) // 4
        self._record(info, model, pt=pt, ct=ct, cached=cached, upstream_cost=cost,
                     estimated=estimated, started=started, status=resp.status_code,
                     stream=False, failovers=failovers, error=None)
        return Response(content=content, status_code=resp.status_code,
                        media_type=resp.headers.get("content-type", "application/json"))

    def _stream_response(self, info: KeyInfo, model: str, resp: httpx.Response,
                         started: float, failovers: int, prompt_chars: int) -> StreamingResponse:
        state = {"usage": None, "chars": 0, "error": None}
        buf = bytearray()

        def _scan(final: bool = False) -> None:
            nonlocal buf
            *lines, rest = bytes(buf).split(b"\n")
            buf = bytearray(rest)
            if final and rest:
                lines.append(rest)
                buf = bytearray()
            for raw in lines:
                line = raw.strip()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if not data or data == b"[DONE]":
                    continue
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    if obj.get("usage"):
                        state["usage"] = obj["usage"]
                    for ch in obj.get("choices") or []:
                        delta = ch.get("delta") or {}
                        state["chars"] += len(delta.get("content") or "")
                        for tc in delta.get("tool_calls") or []:
                            fn = tc.get("function") or {}
                            state["chars"] += len(fn.get("arguments") or "")
                    if obj.get("error"):
                        state["error"] = json.dumps(obj["error"])[:300]

        async def gen():
            try:
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    _scan()
                    yield chunk
            except httpx.HTTPError as exc:
                # After the first byte, upstream errors pass through; the stream just ends.
                state["error"] = f"mid-stream {type(exc).__name__}: {exc}"
            finally:
                _scan(final=True)
                await resp.aclose()
                pt, ct, cached, cost = _parse_usage(state["usage"])
                estimated = state["usage"] is None
                if estimated:
                    pt, ct = prompt_chars // 4, state["chars"] // 4
                self._record(info, model, pt=pt, ct=ct, cached=cached, upstream_cost=cost,
                             estimated=estimated, started=started, status=resp.status_code,
                             stream=True, failovers=failovers, error=state["error"])

        headers = {"Cache-Control": "no-cache"}
        return StreamingResponse(gen(), status_code=resp.status_code,
                                 media_type=resp.headers.get("content-type", "text/event-stream"),
                                 headers=headers)


def build_router(service: ProxyService) -> APIRouter:
    router = APIRouter(prefix="/v1")

    @router.post("/chat/completions")
    async def chat_completions(request: Request) -> Response:
        return await service.chat_completions(request)

    @router.get("/models")
    async def models() -> dict:
        return {"object": "list", "data": [
            {"id": "coding", "object": "model", "owned_by": "forgeline"},
            {"id": "fast", "object": "model", "owned_by": "forgeline"}]}

    return router
