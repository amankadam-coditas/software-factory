"""Run history and per-model spend for one project, read from its .factory files.

events.jsonl and ledger.jsonl are append-only across runs (state.json is overwritten by each new
run), so past runs are rebuilt from them: a run is everything from its `run_started` event to the
next one, and a ledger row belongs to the run whose window holds its timestamp.
"""
from __future__ import annotations

import json
from bisect import bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .models import RunState

# Events whose arrival decides how a run ended, newest wins. `run_resumed` clears the outcome.
_ENDINGS = {"run_finished": "finished", "run_frozen": "frozen", "run_stopped": "stopped",
            "budget_exhausted": "budget"}


def _lines(path: Path) -> Iterator[dict[str, Any]]:
    try:
        fh = open(path, encoding="utf-8")
    except OSError:
        return
    with fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("ts"):
                yield rec


def _new_run(run_id: str, ts: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"run_id": run_id, "feature": data.get("feature"), "started_at": ts, "ended_at": ts,
            "stage": None, "outcome": None, "error": None, "tasks_total": 0, "tasks_done": 0,
            "tasks_failed": 0, "tasks_skipped": 0, "commits": 0, "last_pushed_sha": None,
            "resumes": 0, "stops": 0, "escalations": 0, "change_requests": 0,
            "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0,
            "failovers": 0, "llm_errors": 0, "models": [], "_tasks": {}}


# Outcomes after which nothing but a resume belongs to the run: later events (a server restart's
# errors, a stray emit before the next run starts) must not stretch its duration or blame it.
_CLOSED = ("stopped", "failed", "done", "frozen", "budget")
ERROR_GRACE_S = 5          # the error that explains a failure may land just after FAILED


def _apply_event(run: dict[str, Any], ev: dict[str, Any]) -> None:
    t, d = ev.get("type"), ev.get("data") or {}
    if run["outcome"] in _CLOSED and t != "run_resumed":
        late = (_ts_key(ev["ts"]) - _ts_key(run["ended_at"])).total_seconds()
        if t == "error" and d.get("message") and not run["error"] and late <= ERROR_GRACE_S:
            run["error"] = f"{d.get('where') or 'run'}: {d['message']}"[:300]
        return
    run["ended_at"] = ev["ts"]
    if t == "stage_changed":
        run["stage"] = d.get("stage")
        if d.get("stage") == "DONE":
            run["outcome"] = "done"
        elif d.get("stage") == "FAILED":
            run["outcome"] = "failed"
    elif t in _ENDINGS:
        run["outcome"] = _ENDINGS[t]
        if t == "run_stopped":
            run["stops"] += 1
        if d.get("last_pushed_sha"):
            run["last_pushed_sha"] = d["last_pushed_sha"]
    elif t == "run_resumed":
        run["resumes"] += 1
        if run["outcome"] in ("stopped", None):
            run["outcome"] = None
    elif t == "task_status" and d.get("task"):
        run["_tasks"][d["task"]] = d.get("status")
    elif t == "commit":
        run["commits"] += 1
    elif t == "push" and d.get("sha"):
        run["last_pushed_sha"] = d["sha"]
    elif t == "escalation_requested":
        run["escalations"] += 1
    elif t == "cr_received":
        run["change_requests"] += 1
    elif t == "error" and d.get("message"):
        run["error"] = f"{d.get('where') or 'run'}: {d['message']}"[:300]


def _models_bucket(buckets: dict[str, dict[str, Any]], e: dict[str, Any]) -> None:
    m = e.get("model") or "unknown"
    b = buckets.setdefault(m, {"model": m, "calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                               "cached_tokens": 0, "cost_usd": 0.0, "errors": 0,
                               "latency_ms_total": 0, "estimated_calls": 0, "landed_after_failover": 0,
                               "stages": {}})
    b["calls"] += 1
    b["prompt_tokens"] += int(e.get("prompt_tokens") or 0)
    b["completion_tokens"] += int(e.get("completion_tokens") or 0)
    b["cached_tokens"] += int(e.get("cached_tokens") or 0)
    b["cost_usd"] += float(e.get("cost_usd") or 0.0)
    b["latency_ms_total"] += int(e.get("latency_ms") or 0)
    if int(e.get("status") or 0) >= 400 or e.get("error"):
        b["errors"] += 1
    if e.get("cost_source") in ("estimate", "none"):
        b["estimated_calls"] += 1
    if int(e.get("failovers") or 0) > 0:
        b["landed_after_failover"] += 1
    stage = e.get("stage") or "?"
    b["stages"][stage] = b["stages"].get(stage, 0.0) + float(e.get("cost_usd") or 0.0)


def _finish_models(buckets: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for b in buckets.values():
        b["avg_latency_ms"] = round(b.pop("latency_ms_total") / b["calls"]) if b["calls"] else 0
        b["cost_usd"] = round(b["cost_usd"], 6)
        b["stages"] = {k: round(v, 6) for k, v in sorted(b["stages"].items(), key=lambda kv: -kv[1])}
        out.append(b)
    return sorted(out, key=lambda b: (-b["cost_usd"], -b["calls"]))


def _routes(failovers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    routes: dict[tuple[str, str], dict[str, Any]] = {}
    for ev in failovers:
        d = ev.get("data") or {}
        key = (str(d.get("from") or "?"), str(d.get("to") or "?"))
        r = routes.setdefault(key, {"from": key[0], "to": key[1], "count": 0, "statuses": {},
                                    "last_at": None})
        r["count"] += 1
        st = str(d.get("status") if d.get("status") is not None else "?")
        r["statuses"][st] = r["statuses"].get(st, 0) + 1
        r["last_at"] = ev["ts"]
    return sorted(routes.values(), key=lambda r: -r["count"])


_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def _ts_key(ts: str) -> datetime:
    """Parsed, not compared as text: pydantic leaves out `.ffffff` when it is zero."""
    try:
        d = datetime.fromisoformat(ts)
    except ValueError:
        return _EPOCH
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def read_history(factory_dir: Path, state: RunState | None = None,
                 running: bool = False) -> dict[str, Any]:
    """Every run this project has had, newest first, each with its spend, outcome and a per-model
    breakdown; plus failover routes per run. The live run is filled in from `state`."""
    factory_dir = Path(factory_dir)
    runs: list[dict[str, Any]] = []
    failovers: list[list[dict[str, Any]]] = []
    for ev in _lines(factory_dir / "events.jsonl"):
        t, d = ev.get("type"), ev.get("data") or {}
        if t == "run_started":
            runs.append(_new_run(str(d.get("run_id") or f"run-{len(runs) + 1}"), ev["ts"], d))
            failovers.append([])
            continue
        if not runs:
            continue                    # events written before any run_started: no run to own them
        _apply_event(runs[-1], ev)
        if t == "failover":
            failovers[-1].append(ev)

    starts = [_ts_key(r["started_at"]) for r in runs]
    buckets: list[dict[str, dict[str, Any]]] = [{} for _ in runs]
    for e in _lines(factory_dir / "ledger.jsonl"):
        i = bisect_right(starts, _ts_key(e["ts"])) - 1
        if i < 0:
            continue
        r = runs[i]
        r["calls"] += 1
        r["prompt_tokens"] += int(e.get("prompt_tokens") or 0)
        r["completion_tokens"] += int(e.get("completion_tokens") or 0)
        r["cost_usd"] += float(e.get("cost_usd") or 0.0)
        r["failovers"] += int(e.get("failovers") or 0)
        if int(e.get("status") or 0) >= 400 or e.get("error"):
            r["llm_errors"] += 1
        if r["outcome"] not in _CLOSED and _ts_key(e["ts"]) > _ts_key(r["ended_at"]):
            r["ended_at"] = e["ts"]
        _models_bucket(buckets[i], e)

    for i, r in enumerate(runs):
        tasks: dict[str, Any] = r.pop("_tasks")
        r["tasks_total"] = len(tasks)
        r["tasks_done"] = sum(s == "DONE" for s in tasks.values())
        r["tasks_failed"] = sum(s == "FAILED" for s in tasks.values())
        r["tasks_skipped"] = sum(s == "SKIPPED" for s in tasks.values())
        r["cost_usd"] = round(r["cost_usd"], 6)
        r["models"] = _finish_models(buckets[i])
        r["failover_routes"] = _routes(failovers[i])
        r["current"] = False

    if state is not None:
        cur = next((r for r in runs if r["run_id"] == state.run_id), None)
        if cur is not None:
            cur["current"] = True
            cur["feature"] = cur["feature"] or state.feature
            cur["stage"] = state.stage
            if state.tasks:                     # the plan, not just the tasks that have started
                cur["tasks_total"] = len(state.tasks)
                cur["tasks_done"] = sum(t.status == "DONE" for t in state.tasks)
                cur["tasks_failed"] = sum(t.status == "FAILED" for t in state.tasks)
                cur["tasks_skipped"] = sum(t.status == "SKIPPED" for t in state.tasks)
            cur["last_pushed_sha"] = state.last_pushed_sha or cur["last_pushed_sha"]
            if running:
                cur["outcome"] = "running"
            elif state.error and cur["outcome"] is None:
                cur["outcome"] = "failed" if state.stage == "FAILED" else None
            if state.error:
                cur["error"] = state.error[:300]

    for r in runs:
        if r["outcome"] is None:
            # The process went away mid-run (crash, kill, server restart) without a stop event.
            r["outcome"] = "interrupted"
    runs.reverse()
    return {"runs": runs, "total_cost_usd": round(sum(r["cost_usd"] for r in runs), 6)}


def read_usage(factory_dir: Path, run_id: str | None = None,
               state: RunState | None = None) -> dict[str, Any]:
    """Spend per model and failover routes, for one run (`run_id`, or "current") or all runs."""
    hist = read_history(factory_dir, state)
    runs = hist["runs"]
    if run_id:
        rid = state.run_id if run_id == "current" and state is not None else run_id
        runs = [r for r in runs if r["run_id"] == rid]
    if run_id and not runs:
        return {"run_id": run_id, "models": [], "failover_routes": [], "calls": 0, "cost_usd": 0.0,
                "failovers": 0}
    if len(runs) == 1:
        r = runs[0]
        return {"run_id": r["run_id"], "models": r["models"], "failover_routes": r["failover_routes"],
                "calls": r["calls"], "cost_usd": r["cost_usd"], "failovers": r["failovers"]}
    # All runs: merge the per-run buckets.
    merged: dict[str, dict[str, Any]] = {}
    for r in runs:
        for m in r["models"]:
            b = merged.setdefault(m["model"], {"model": m["model"], "calls": 0, "prompt_tokens": 0,
                                                "completion_tokens": 0, "cached_tokens": 0,
                                                "cost_usd": 0.0, "errors": 0, "lat": 0,
                                                "estimated_calls": 0, "landed_after_failover": 0,
                                                "stages": {}})
            for k in ("calls", "prompt_tokens", "completion_tokens", "cached_tokens", "errors",
                      "estimated_calls", "landed_after_failover"):
                b[k] += m[k]
            b["cost_usd"] += m["cost_usd"]
            b["lat"] += m["avg_latency_ms"] * m["calls"]
            for s, c in m["stages"].items():
                b["stages"][s] = b["stages"].get(s, 0.0) + c
    models = []
    for b in merged.values():
        b["avg_latency_ms"] = round(b.pop("lat") / b["calls"]) if b["calls"] else 0
        b["cost_usd"] = round(b["cost_usd"], 6)
        b["stages"] = {k: round(v, 6) for k, v in sorted(b["stages"].items(), key=lambda kv: -kv[1])}
        models.append(b)
    models.sort(key=lambda b: (-b["cost_usd"], -b["calls"]))
    routes: dict[tuple[str, str], dict[str, Any]] = {}
    for r in runs:
        for fr in r["failover_routes"]:
            x = routes.setdefault((fr["from"], fr["to"]), {"from": fr["from"], "to": fr["to"],
                                                           "count": 0, "statuses": {}, "last_at": None})
            x["count"] += fr["count"]
            for s, c in fr["statuses"].items():
                x["statuses"][s] = x["statuses"].get(s, 0) + c
            if fr["last_at"] and (x["last_at"] is None or _ts_key(fr["last_at"]) > _ts_key(x["last_at"])):
                x["last_at"] = fr["last_at"]
    return {"run_id": None, "models": models,
            "failover_routes": sorted(routes.values(), key=lambda r: -r["count"]),
            "calls": sum(r["calls"] for r in runs), "cost_usd": hist["total_cost_usd"],
            "failovers": sum(r["failovers"] for r in runs)}
