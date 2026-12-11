"""Rank an OpenAI-compatible provider's models for ForgeLine's coding harness.

Reads UPSTREAM_BASE_URL / UPSTREAM_API_KEY / UPSTREAM_EXTRA_HEADERS / UPSTREAM_RPM and
the task limits from the project's .env (via backend.config), unless overridden.
The API key is never printed.

Each candidate gets, per sample:
  forced    one request with tool_choice forcing get_ping -> valid call with args?
  auto      tool_choice "auto" with an instruction to use the tool -> valid call?
  loop      an agent round-trip: a tool result is fed back and the model must make
            the *next* tool call (read_file -> edit_file) with correct arguments
and once per model:
  context   the auto request padded to --context-tokens (OpenCode sends ~16k tokens of
            system prompt and tool schemas on every call) -> realistic latency

Usage (from the project root):
  .venv/Scripts/python .claude/skills/pick-factory-model/scripts/rank_models.py --list
  .venv/Scripts/python .claude/skills/pick-factory-model/scripts/rank_models.py \
      --models a/b,c/d --samples 3 --out .factory-model-rank.json
  ... --auto-candidates          probe every chat-capable model the provider lists
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Models that cannot drive a coding agent, by id fragment.
EXCLUDE = re.compile(
    r"embed|rerank|clip|guard|safety|moderation|pii|gliner|translate|riva|whisper|tts|"
    r"asr|speech|audio|vision-only|ocr|detector|calibration|reward|starcoder|"
    r"image|video|diffusion|sdxl|flux|parakeet|canary|decider|cosmos", re.IGNORECASE)

PING = {"type": "function", "function": {
    "name": "get_ping", "description": "Return a ping with the given message.",
    "parameters": {"type": "object", "properties": {"msg": {"type": "string"}},
                   "required": ["msg"]}}}
READ = {"type": "function", "function": {
    "name": "read_file", "description": "Read a file from the repository.",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                   "required": ["path"]}}}
EDIT = {"type": "function", "function": {
    "name": "edit_file", "description": "Replace old_text with new_text in a file.",
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string"}, "old_text": {"type": "string"},
        "new_text": {"type": "string"}}, "required": ["path", "old_text", "new_text"]}}}

FILLER = ('def handler_{i}(request):\n    """Handle request {i}; validates input and returns '
          'a response dict."""\n    data = request.get("payload", {{}})\n    if not data:\n'
          '        return {{"status": 400, "error": "empty payload"}}\n'
          '    return {{"status": 200, "items": [x for x in data if x]}}\n\n')


class Prober:
    def __init__(self, base: str, key: str, headers: dict, rpm: int, timeout: float) -> None:
        self.url = base.rstrip("/")
        self.headers = {"Authorization": f"Bearer {key}", **headers}
        self.spacing = 60.0 / rpm if rpm > 0 else 0.0
        self._last = 0.0
        self.client = httpx.AsyncClient(timeout=timeout)

    async def _pace(self) -> None:
        wait = self._last + self.spacing - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last = time.monotonic()

    async def models(self) -> list[str]:
        r = await self.client.get(self.url + "/models", headers=self.headers)
        r.raise_for_status()
        return sorted(m["id"] for m in r.json().get("data", []))

    async def chat(self, model: str, messages: list, tools: list, choice) -> tuple[dict, float, str]:
        await self._pace()
        payload = {"model": model, "messages": messages, "tools": tools, "tool_choice": choice,
                   "max_tokens": 400, "temperature": 0}
        t0 = time.monotonic()
        try:
            r = await self.client.post(self.url + "/chat/completions", json=payload,
                                       headers=self.headers)
        except httpx.HTTPError as e:
            return {}, time.monotonic() - t0, f"{type(e).__name__}"
        secs = time.monotonic() - t0
        if r.status_code != 200:
            return {}, secs, f"HTTP {r.status_code}: {r.text[:120]}"
        try:
            return r.json(), secs, ""
        except ValueError:
            return {}, secs, "non-JSON body"


def tool_call(data: dict) -> tuple[str | None, dict | None, dict | None]:
    """(name, args, raw_call) of the first tool call, args parsed."""
    try:
        call = data["choices"][0]["message"]["tool_calls"][0]
        fn = call["function"]
        args = fn["arguments"]
        args = json.loads(args) if isinstance(args, str) else args
        return fn["name"], args if isinstance(args, dict) else None, call
    except (KeyError, IndexError, TypeError, ValueError):
        return None, None, None


async def probe_model(p: Prober, model: str, samples: int, ctx_tokens: int) -> dict:
    res = {"model": model, "forced": 0, "auto": 0, "loop": 0, "samples": samples,
           "latency": [], "context_latency": None, "context_ok": False, "errors": []}
    ask = [{"role": "user", "content": "Call get_ping with msg set to 'hello'."}]
    for _ in range(samples):
        data, secs, err = await p.chat(model, ask, [PING],
                                       {"type": "function", "function": {"name": "get_ping"}})
        name, args, _ = tool_call(data)
        res["forced"] += int(name == "get_ping" and isinstance((args or {}).get("msg"), str)
                             and bool(args.get("msg")))
        if err:
            res["errors"].append(f"forced: {err}")
        else:
            res["latency"].append(secs)

        data, secs, err = await p.chat(model, ask, [PING], "auto")
        name, args, _ = tool_call(data)
        res["auto"] += int(name == "get_ping" and bool((args or {}).get("msg")))
        if err:
            res["errors"].append(f"auto: {err}")
        else:
            res["latency"].append(secs)

        # Agent round-trip: read, get the content back, then make the right edit.
        msgs = [{"role": "system", "content": "You are a coding agent. Use the tools to act; "
                 "never answer in prose when a tool can do the job."},
                {"role": "user", "content": "In calc/ops.py rename the function `sub` to "
                 "`subtract`. Read the file first."}]
        data, secs, err = await p.chat(model, msgs, [READ, EDIT], "auto")
        name, args, call = tool_call(data)
        ok = False
        if name == "read_file" and call:
            msgs.append({"role": "assistant", "content": None, "tool_calls": [call]})
            msgs.append({"role": "tool", "tool_call_id": call.get("id", "call_0"),
                         "content": "def sub(a, b):\n    return a - b\n"})
            data, secs2, err = await p.chat(model, msgs, [READ, EDIT], "auto")
            name, args, _ = tool_call(data)
            a = args or {}
            ok = (name == "edit_file" and "ops.py" in str(a.get("path", ""))
                  and "sub" in str(a.get("old_text", ""))
                  and "subtract" in str(a.get("new_text", "")))
        elif name == "edit_file":
            ok = False   # edited blind, without reading: the harness tolerates it poorly
        res["loop"] += int(ok)
        if err:
            res["errors"].append(f"loop: {err}")

    if ctx_tokens > 0:
        pad = "".join(FILLER.format(i=i) for i in range(max(1, ctx_tokens * 4 // len(FILLER))))
        big = [{"role": "system", "content": "Repository context follows.\n\n" + pad}, *ask]
        data, secs, err = await p.chat(model, big, [PING, READ, EDIT], "auto")
        name, args, _ = tool_call(data)
        res["context_latency"] = round(secs, 2) if not err else None
        res["context_ok"] = name == "get_ping"
        if err:
            res["errors"].append(f"context: {err}")
    return res


def summarize(r: dict, turns: int, timeout: int) -> dict:
    n = r["samples"]
    rel = (r["forced"] + r["auto"] + r["loop"]) / (3 * n) if n else 0.0
    p50 = round(statistics.median(r["latency"]), 2) if r["latency"] else None
    per_call = r["context_latency"] or p50
    est = round(per_call * turns, 1) if per_call else None
    fits = est is not None and est <= 0.6 * timeout
    r.update(reliability=round(rel, 2), p50_small=p50, est_task_seconds=est,
             fits_budget=fits)
    if rel < 0.85 or not r["context_ok"]:
        r["verdict"] = "reject: unreliable tool calls"
    elif not fits:
        r["verdict"] = "fallback only: too slow for the task budget"
    else:
        r["verdict"] = "candidate"
    return r


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="list models (excluded ones marked) and exit")
    ap.add_argument("--models", default="", help="comma-separated model ids to probe")
    ap.add_argument("--auto-candidates", action="store_true",
                    help="probe every listed model not matching the exclusion pattern")
    ap.add_argument("--samples", type=int, default=3)
    ap.add_argument("--context-tokens", type=int, default=16000)
    ap.add_argument("--base-url", default="")
    ap.add_argument("--key-env", default="", help="env var holding the key (default: .env UPSTREAM_API_KEY)")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--out", default="", help="write full JSON results here")
    a = ap.parse_args()

    import os
    from backend.config import Settings
    s = Settings()
    base = a.base_url or s.UPSTREAM_BASE_URL
    key = os.environ.get(a.key_env, "") if a.key_env else s.UPSTREAM_API_KEY
    if not key:
        print("No API key: set UPSTREAM_API_KEY in .env or pass --key-env", file=sys.stderr)
        return 2
    p = Prober(base, key, s.UPSTREAM_EXTRA_HEADERS, s.UPSTREAM_RPM, a.timeout)
    try:
        listed = await p.models()
        if a.list:
            for m in listed:
                print(("  skip " if EXCLUDE.search(m) else "  cand ") + m)
            print(f"{len(listed)} models, {sum(not EXCLUDE.search(m) for m in listed)} candidates")
            return 0
        models = [m.strip() for m in a.models.split(",") if m.strip()]
        if a.auto_candidates:
            models += [m for m in listed if not EXCLUDE.search(m) and m not in models]
        if not models:
            print("Nothing to probe: pass --models or --auto-candidates", file=sys.stderr)
            return 2
        unknown = [m for m in models if m not in listed]
        if unknown:
            print(f"warning: not in the provider's /models list: {unknown}", file=sys.stderr)
        turns, timeout = s.MAX_TURNS_PER_TASK, s.TASK_TIMEOUT_SEC
        results = []
        for m in models:
            print(f"probing {m} ...", file=sys.stderr, flush=True)
            results.append(summarize(await probe_model(p, m, a.samples, a.context_tokens),
                                     turns, timeout))
    finally:
        await p.client.aclose()

    order = {"candidate": 0, "fallback only: too slow for the task budget": 1}
    results.sort(key=lambda r: (order.get(r["verdict"], 2), -r["reliability"],
                                r["est_task_seconds"] or 1e9))
    n = a.samples
    print(f"\nProvider: {base}   budget: {turns} turns in {timeout}s "
          f"(target <= {int(0.6 * timeout)}s)   samples: {n}\n")
    print("| model | forced | auto | loop | ctx ok | p50 small (s) | ctx latency (s) | est task (s) | verdict |")
    print("|---|---|---|---|---|---|---|---|---|")
    for r in results:
        print(f"| {r['model']} | {r['forced']}/{n} | {r['auto']}/{n} | {r['loop']}/{n} | "
              f"{'yes' if r['context_ok'] else 'no'} | {r['p50_small']} | {r['context_latency']} | "
              f"{r['est_task_seconds']} | {r['verdict']} |")
    for r in results:
        if r["errors"]:
            print(f"\n{r['model']} errors: {r['errors'][:4]}")
    if a.out:
        Path(a.out).write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"\nJSON written to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
