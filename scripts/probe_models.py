"""Probe every configured model with one forced tool call.

Exit code is non-zero if the primary coding model fails."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import httpx
from rich.console import Console
from rich.table import Table

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import Settings, get_settings  # noqa: E402

TOOL = {
    "type": "function",
    "function": {
        "name": "get_ping",
        "description": "Return a ping with the given message.",
        "parameters": {"type": "object", "properties": {"msg": {"type": "string"}},
                       "required": ["msg"]},
    },
}


async def probe_one(client: httpx.AsyncClient, s: Settings, model: str) -> dict:
    headers = {"Authorization": f"Bearer {s.UPSTREAM_API_KEY}", **s.UPSTREAM_EXTRA_HEADERS}
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "Call get_ping with msg set to 'hello'."}],
        "tools": [TOOL],
        "tool_choice": {"type": "function", "function": {"name": "get_ping"}},
        "max_tokens": 200,
        "temperature": 0,
    }
    url = s.UPSTREAM_BASE_URL.rstrip("/") + "/chat/completions"
    t0 = time.monotonic()
    result = {"model": model, "status": None, "tool_ok": False, "latency_ms": None,
              "tokens": None, "detail": ""}
    try:
        r = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        result["detail"] = f"{type(exc).__name__}: {exc}"
        return result
    result["status"] = r.status_code
    result["latency_ms"] = int((time.monotonic() - t0) * 1000)
    try:
        data = r.json()
    except ValueError:
        result["detail"] = r.text[:200]
        return result
    if r.status_code != 200:
        result["detail"] = json.dumps(data)[:200]
        return result
    usage = data.get("usage") or {}
    result["tokens"] = usage.get("total_tokens") or (
        (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0))
    try:
        calls = data["choices"][0]["message"].get("tool_calls") or []
        call = calls[0]["function"]
        args = json.loads(call["arguments"]) if isinstance(call["arguments"], str) \
            else call["arguments"]
        result["tool_ok"] = call["name"] == "get_ping" and isinstance(args.get("msg"), str)
        result["detail"] = f"args={args}"
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        result["detail"] = f"no valid tool call ({type(exc).__name__})"
    return result


async def key_info(client: httpx.AsyncClient, s: Settings) -> dict | None:
    """OpenRouter exposes GET /api/v1/key; other providers usually 404."""
    url = s.UPSTREAM_BASE_URL.rstrip("/") + "/key"
    try:
        r = await client.get(url, headers={"Authorization": f"Bearer {s.UPSTREAM_API_KEY}"})
        if r.status_code == 200:
            return r.json().get("data", r.json())
    except (httpx.HTTPError, ValueError):
        pass
    return None


async def main(settings: Settings | None = None) -> int:
    s = settings or get_settings()
    console = Console()
    models: list[tuple[str, str]] = []
    if s.MODEL_CODING_PRIMARY:
        models.append(("coding-primary", s.MODEL_CODING_PRIMARY))
    models += [("coding-fallback", m) for m in s.coding_chain[1:]]
    if s.MODEL_FAST:
        models.append(("fast", s.MODEL_FAST))
    if not s.UPSTREAM_API_KEY or not models:
        console.print("[red]UPSTREAM_API_KEY and MODEL_CODING_PRIMARY must be set in .env[/red]")
        return 2

    async with httpx.AsyncClient(timeout=90) as client:
        results = await asyncio.gather(*(probe_one(client, s, m) for _, m in models))
        info = await key_info(client, s)

    table = Table(title=f"Model probe — {s.UPSTREAM_BASE_URL}")
    for col in ("role", "model", "HTTP", "tool call", "latency ms", "tokens", "detail"):
        table.add_column(col)
    for (role, _), r in zip(models, results):
        table.add_row(role, r["model"], str(r["status"]),
                      "[green]yes[/green]" if r["tool_ok"] else "[red]no[/red]",
                      str(r["latency_ms"]), str(r["tokens"]), r["detail"][:80])
    console.print(table)
    if info:
        console.print(f"Key info: {json.dumps(info)}")
    else:
        console.print("Key info: not exposed by this provider")
    return 0 if results[0]["tool_ok"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
