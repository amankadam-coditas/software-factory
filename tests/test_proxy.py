import asyncio
import json
import time

import httpx
import pytest
import respx

from backend.app import build_context, create_app
from backend.proxy.llm_proxy import BUDGET_CODE, Throttle
from tests.conftest import make_settings

UP = "https://upstream.test/v1/chat/completions"

SSE_CHUNKS = [
    b'data: {"id":"1","choices":[{"index":0,"delta":{"content":"Hel"}}]}\n\n',
    b'data: {"id":"1","choices":[{"index":0,"delta":{"content":"lo"}}]}\n\n',
    b'data: {"id":"1","choices":[],"usage":{"prompt_tokens":11,"completion_tokens":2,'
    b'"prompt_tokens_details":{"cached_tokens":4}}}\n\n',
    b"data: [DONE]\n\n",
]


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks, fail_after=None):
        self.chunks, self.fail_after = chunks, fail_after

    async def __aiter__(self):
        for i, c in enumerate(self.chunks):
            if self.fail_after is not None and i == self.fail_after:
                raise httpx.ReadError("connection reset mid-stream")
            yield c


def sse(chunks=SSE_CHUNKS, fail_after=None, status=200):
    return httpx.Response(status, headers={"content-type": "text/event-stream"},
                          stream=ChunkStream(chunks, fail_after))


@pytest.fixture
def ctx(tmp_path):
    def _make(**kw):
        c = build_context(make_settings(**kw), tmp_path / ".factory")
        c.proxy.backoff_base = 0.0
        return c
    return _make


def client_for(c):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(c)),
                             base_url="http://proxy")


def body(stream=True, model="coding"):
    return {"model": model, "stream": stream, "messages": [{"role": "user", "content": "hi"}]}


async def call(c, key, payload):
    async with client_for(c) as cl:
        r = await cl.post("/v1/chat/completions", json=payload,
                          headers={"Authorization": f"Bearer {key}"})
        await r.aread()
        return r


@respx.mock(assert_all_mocked=False)
async def test_streaming_passthrough_is_byte_identical_and_metered(respx_mock, ctx):
    c = ctx()
    route = respx_mock.post(UP).mock(return_value=sse())
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    r = await call(c, key, body())
    assert r.status_code == 200
    assert r.content == b"".join(SSE_CHUNKS)
    sent = json.loads(route.calls[0].request.content)
    assert sent["model"] == "model-a"
    assert sent["stream_options"] == {"include_usage": True}
    u = c.ledger.task_usage("T-01")
    assert (u.prompt_tokens, u.completion_tokens) == (11, 2)
    line = json.loads((c.factory_dir / "ledger.jsonl").read_text().splitlines()[0])
    assert line["cached_tokens"] == 4 and line["task_id"] == "T-01"


@respx.mock(assert_all_mocked=False)
async def test_non_stream_usage_and_price_table(respx_mock, ctx):
    c = ctx(MODEL_PRICES={"model-a": [1.0, 2.0]})
    respx_mock.post(UP).mock(return_value=httpx.Response(200, json={
        "choices": [{"message": {"content": "ok"}}],
        "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 500_000}}))
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    r = await call(c, key, body(stream=False))
    assert r.json()["choices"][0]["message"]["content"] == "ok"
    assert c.ledger.totals().cost_usd == pytest.approx(2.0)


@respx.mock(assert_all_mocked=False)
async def test_unknown_or_revoked_key_401(respx_mock, ctx):
    c = ctx()
    assert (await call(c, "nope", body())).status_code == 401
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    c.proxy.registry.revoke(key)
    assert (await call(c, key, body())).status_code == 401


@respx.mock(assert_all_mocked=False)
async def test_429_then_200_retries_same_model(respx_mock, ctx):
    c = ctx()
    route = respx_mock.post(UP).mock(side_effect=[httpx.Response(429, json={"error": "rl"}),
                                                  sse()])
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    r = await call(c, key, body())
    assert r.status_code == 200
    models = [json.loads(call_.request.content)["model"] for call_ in route.calls]
    assert models == ["model-a", "model-a"]


@respx.mock(assert_all_mocked=False)
async def test_repeated_503_fails_over_and_repins(respx_mock, ctx):
    c = ctx()
    seen = []

    def handler(request):
        m = json.loads(request.content)["model"]
        seen.append(m)
        return httpx.Response(503, json={"error": "down"}) if m == "model-a" else sse()

    respx_mock.post(UP).mock(side_effect=handler)
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    r = await call(c, key, body())
    assert r.status_code == 200
    assert seen == ["model-a"] * 3 + ["model-b"]
    assert c.proxy.registry.lookup(key).pinned_model == "model-b"
    seen.clear()
    await call(c, key, body())
    assert seen == ["model-b"]  # stays pinned
    assert c.ledger.totals().failovers == 1


@respx.mock(assert_all_mocked=False)
async def test_connect_error_counts_as_retryable(respx_mock, ctx):
    c = ctx()
    route = respx_mock.post(UP).mock(side_effect=[httpx.ConnectError("refused"), sse()])
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    assert (await call(c, key, body())).status_code == 200
    assert route.call_count == 2


@respx.mock(assert_all_mocked=False)
async def test_error_after_first_chunk_is_not_retried(respx_mock, ctx):
    c = ctx()
    route = respx_mock.post(UP).mock(return_value=sse(fail_after=1))
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    async with client_for(c) as cl:
        try:
            r = await cl.post("/v1/chat/completions", json=body(),
                              headers={"Authorization": f"Bearer {key}"})
            content = r.content
        except Exception:
            content = b""
    assert route.call_count == 1
    assert content in (SSE_CHUNKS[0], b"")
    line = json.loads((c.factory_dir / "ledger.jsonl").read_text().splitlines()[-1])
    assert "mid-stream" in line["error"]


@respx.mock(assert_all_mocked=False)
async def test_turn_cap_returns_sentinel(respx_mock, ctx):
    c = ctx(MAX_TURNS_PER_TASK=2)
    events = []
    c.proxy.emit = events.append
    respx_mock.post(UP).mock(side_effect=lambda req: sse())
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    for _ in range(2):
        assert (await call(c, key, body())).status_code == 200
    r = await call(c, key, body())
    assert r.status_code == 400
    assert r.json()["error"]["code"] == BUDGET_CODE
    assert any(e.type == "budget_exhausted" for e in events)


@respx.mock(assert_all_mocked=False)
async def test_token_cap(respx_mock, ctx):
    c = ctx(MAX_TOKENS_PER_TASK=10)
    respx_mock.post(UP).mock(side_effect=lambda req: sse())
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    assert (await call(c, key, body())).status_code == 200  # 13 tokens used
    assert (await call(c, key, body())).json()["error"]["code"] == BUDGET_CODE


@respx.mock(assert_all_mocked=False)
async def test_optional_keys_rejected_after_reserve_threshold(respx_mock, ctx):
    c = ctx(MAX_RUN_BUDGET_USD=1.0, RESERVE_FOR_CR_USD=0.4,
            MODEL_PRICES={"model-a": [600_000.0, 0.0]})  # 11 prompt tokens -> $6.6
    respx_mock.post(UP).mock(side_effect=lambda req: sse())
    k1 = c.proxy.registry.issue("T-01", "BUILD", "coding")
    assert (await call(c, k1, body())).status_code == 200
    opt = c.proxy.registry.issue("QA", "QA", "coding", optional=True)
    assert (await call(c, opt, body())).json()["error"]["code"] == BUDGET_CODE
    normal = c.proxy.registry.issue("T-02", "BUILD", "coding")
    assert (await call(c, normal, body())).status_code == 400   # over full budget
    cr = c.proxy.registry.issue("T-03", "BUILD", "coding", cr_task=True)
    assert (await call(c, cr, body())).status_code == 200


@respx.mock(assert_all_mocked=False)
async def test_optional_rejected_only_inside_reserve(respx_mock, ctx):
    c = ctx(MAX_RUN_BUDGET_USD=10.0, RESERVE_FOR_CR_USD=4.0,
            MODEL_PRICES={"model-a": [600_000.0, 0.0]})  # $6.6 spent: inside reserve only
    respx_mock.post(UP).mock(side_effect=lambda req: sse())
    k1 = c.proxy.registry.issue("T-01", "BUILD", "coding")
    await call(c, k1, body())
    assert (await call(c, c.proxy.registry.issue("T-02", "BUILD", "coding"),
                       body())).status_code == 200
    assert (await call(c, c.proxy.registry.issue("QA", "QA", "coding", optional=True),
                       body())).status_code == 400


@respx.mock(assert_all_mocked=False)
async def test_stream_options_rejected_is_dropped(respx_mock, ctx):
    c = ctx()
    sent = []

    def handler(req):
        p = json.loads(req.content)
        sent.append(p)
        if "stream_options" in p:
            return httpx.Response(400, json={"error": "unknown field stream_options"})
        return sse(chunks=SSE_CHUNKS[:2] + SSE_CHUNKS[3:])

    respx_mock.post(UP).mock(side_effect=handler)
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    r = await call(c, key, body())
    assert r.status_code == 200 and len(sent) == 2
    line = json.loads((c.factory_dir / "ledger.jsonl").read_text().splitlines()[-1])
    assert line["cost_source"] == "estimate" and line["completion_tokens"] >= 1


async def test_throttle_spaces_requests():
    t = Throttle(rpm=600)  # 0.1 s apart
    start = time.monotonic()
    await asyncio.gather(*(t.acquire() for _ in range(4)))
    assert time.monotonic() - start >= 0.29


async def test_throttle_disabled():
    t = Throttle(rpm=0)
    start = time.monotonic()
    for _ in range(50):
        await t.acquire()
    assert time.monotonic() - start < 0.05


@respx.mock(assert_all_mocked=False)
async def test_models_endpoint(respx_mock, ctx):
    async with client_for(ctx()) as cl:
        ids = [m["id"] for m in (await cl.get("/v1/models")).json()["data"]]
    assert ids == ["coding", "fast"]
