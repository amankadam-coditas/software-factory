"""P3: run history per project and per-model spend with failover routes."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx

from backend.app import build_context, create_app
from backend.history import read_history, read_usage
from backend.models import Event, LedgerEntry, RunState, Task
from tests.conftest import make_settings

T0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def write(factory, events, ledger=()):
    factory.mkdir(parents=True, exist_ok=True)
    with open(factory / "events.jsonl", "w", encoding="utf-8") as fh:
        for ts, type_, data in events:
            fh.write(Event(ts=ts, type=type_, data=data).model_dump_json() + "\n")
        fh.write("not json\n")                              # a torn line is skipped, not fatal
    with open(factory / "ledger.jsonl", "w", encoding="utf-8") as fh:
        for ts, model, cost, extra in ledger:
            fh.write(LedgerEntry(ts=ts, key="k", task_id="T-01", stage=extra.get("stage", "BUILD"),
                                 tier="coding", model=model, prompt_tokens=100, completion_tokens=10,
                                 cost_usd=cost, latency_ms=extra.get("latency", 1000),
                                 status=extra.get("status", 200), failovers=extra.get("failovers", 0),
                                 cost_source=extra.get("source", "price_table")).model_dump_json() + "\n")


def task(id_, status="PENDING"):
    return Task(id=id_, title=id_, description="", target_files=[], test_targets=[], status=status)


def three_runs(factory):
    write(factory, [
        (at(-1), "stage_changed", {"stage": "SCOUT"}),           # before any run: owned by none
        (at(0), "run_started", {"run_id": "r1"}),
        (at(0.5), "stage_changed", {"stage": "FAILED"}),
        (at(0.5), "error", {"where": "SCOUT", "message": "push dry-run failed"}),
        (at(10), "run_started", {"run_id": "r2", "feature": "dark mode"}),
        (at(11), "task_status", {"task": "T-01", "status": "RUNNING"}),
        (at(12), "failover", {"from": "a/big", "to": "b/backup", "status": 429}),
        (at(13), "failover", {"from": "a/big", "to": "b/backup", "status": 503}),
        (at(14), "commit", {"sha": "c1"}),
        (at(14), "task_status", {"task": "T-01", "status": "DONE", "commit": "c1"}),
        (at(14.5), "push", {"sha": "c1"}),
        (at(15), "task_status", {"task": "T-02", "status": "FAILED"}),
        (at(16), "run_stopped", {"stage": "BUILD"}),
        (at(17), "run_resumed", {"run_id": "r2", "stage": "BUILD"}),
        (at(18), "escalation_requested", {"id": "e1"}),
        (at(19), "cr_received", {"cr": "CR-1"}),
        (at(20), "run_finished", {"done": 1, "total": 2, "last_pushed_sha": "c1"}),
        (at(30), "run_started", {"run_id": "r3", "feature": "export csv"}),
        (at(31), "task_status", {"task": "T-01", "status": "RUNNING"}),
    ], [
        (at(-2), "a/big", 9.0, {}),                             # before any run: not counted
        (at(11), "a/big", 0.10, {"stage": "PLAN"}),
        (at(12), "b/backup", 0.02, {"failovers": 1, "latency": 3000}),
        (at(13), "b/backup", 0.03, {"failovers": 1, "status": 500, "source": "estimate"}),
        (at(31), "a/big", 0.50, {}),
    ])


def test_runs_are_split_at_run_started_newest_first(tmp_path):
    f = tmp_path / ".factory"
    three_runs(f)
    runs = read_history(f)["runs"]
    assert [r["run_id"] for r in runs] == ["r3", "r2", "r1"]
    r3, r2, r1 = runs
    assert r1["outcome"] == "failed" and r1["stage"] == "FAILED" and "push dry-run" in r1["error"]
    assert r1["calls"] == 0 and r1["cost_usd"] == 0
    # stopped, resumed and then finished: the last word wins
    assert r2["outcome"] == "finished" and r2["feature"] == "dark mode"
    assert (r2["stops"], r2["resumes"], r2["escalations"], r2["change_requests"]) == (1, 1, 1, 1)
    assert (r2["tasks_total"], r2["tasks_done"], r2["tasks_failed"], r2["commits"]) == (2, 1, 1, 1)
    assert r2["last_pushed_sha"] == "c1"
    assert r2["calls"] == 3 and abs(r2["cost_usd"] - 0.15) < 1e-9
    assert r2["failovers"] == 2 and r2["llm_errors"] == 1
    # no ending event and no live state: the process went away mid-run
    assert r3["outcome"] == "interrupted" and r3["cost_usd"] == 0.5
    assert read_history(f)["total_cost_usd"] == 0.65


def test_a_run_breaks_spend_down_by_model_and_failover_route(tmp_path):
    f = tmp_path / ".factory"
    three_runs(f)
    r2 = read_history(f)["runs"][1]
    by = {m["model"]: m for m in r2["models"]}
    assert list(by) == ["a/big", "b/backup"]                  # most expensive first
    b = by["b/backup"]
    assert b["calls"] == 2 and b["errors"] == 1 and b["estimated_calls"] == 1
    assert b["landed_after_failover"] == 2 and b["avg_latency_ms"] == 2000
    assert by["a/big"]["stages"] == {"PLAN": 0.1}
    [route] = r2["failover_routes"]
    assert (route["from"], route["to"], route["count"]) == ("a/big", "b/backup", 2)
    assert route["statuses"] == {"429": 1, "503": 1}


def test_the_live_run_takes_its_plan_and_status_from_state(tmp_path):
    f = tmp_path / ".factory"
    three_runs(f)
    st = RunState(run_id="r3", repo="x", feature="export csv", stage="BUILD",
                  tasks=[task("T-01", "DONE"), task("T-02"), task("T-03")])
    r3 = read_history(f, st, running=True)["runs"][0]
    assert r3["current"] and r3["outcome"] == "running" and r3["stage"] == "BUILD"
    assert (r3["tasks_total"], r3["tasks_done"]) == (3, 1)
    # the same run with the server gone: interrupted, and resumable from the UI
    assert read_history(f, st, running=False)["runs"][0]["outcome"] == "interrupted"


def test_usage_for_one_run_or_all_runs(tmp_path):
    f = tmp_path / ".factory"
    three_runs(f)
    st = RunState(run_id="r3", repo="x", feature="export csv")
    cur = read_usage(f, "current", st)
    assert cur["run_id"] == "r3" and [m["model"] for m in cur["models"]] == ["a/big"]
    assert read_usage(f, "r2")["failover_routes"][0]["count"] == 2
    allr = read_usage(f)
    big = next(m for m in allr["models"] if m["model"] == "a/big")
    assert big["calls"] == 2 and abs(big["cost_usd"] - 0.6) < 1e-9
    assert allr["calls"] == 4 and allr["failovers"] == 2 and allr["failover_routes"][0]["count"] == 2
    assert read_usage(f, "nope")["models"] == []


def test_timestamps_without_microseconds_still_order_correctly(tmp_path):
    """pydantic writes 10:00:00Z (no fraction) when microseconds are 0; text ordering would put
    10:00:00.5Z before it and misfile the ledger row."""
    f = tmp_path / ".factory"
    write(f, [(at(0), "run_started", {"run_id": "r1"})],
          [(at(0) + timedelta(microseconds=500000), "m", 0.1, {})])
    assert "T10:00:00Z" in (f / "events.jsonl").read_text()
    assert read_history(f)["runs"][0]["calls"] == 1


def test_events_after_a_run_ended_do_not_stretch_or_blame_it(tmp_path):
    f = tmp_path / ".factory"
    write(f, [(at(0), "run_started", {"run_id": "r1"}),
              (at(20), "run_stopped", {"stage": "BUILD"}),
              (at(300), "error", {"where": "server", "message": "restart noise"}),
              (at(300), "test_run", {"stage": "VERIFY"}),
              (at(400), "run_started", {"run_id": "r2"}),
              (at(401), "stage_changed", {"stage": "FAILED"}),
              (at(401) + timedelta(seconds=1), "error", {"where": "SCOUT", "message": "push rejected"})],
          [(at(310), "m", 0.1, {})])                           # spend after the stop still counts
    r2, r1 = read_history(f)["runs"]
    assert r1["ended_at"] == at(20).isoformat().replace("+00:00", "Z") and r1["error"] is None
    assert r1["calls"] == 1
    assert r2["error"] == "SCOUT: push rejected"


def test_missing_files_mean_no_history(tmp_path):
    assert read_history(tmp_path / "nothing") == {"runs": [], "total_cost_usd": 0}
    assert read_usage(tmp_path / "nothing")["models"] == []


async def test_history_and_usage_routes(tmp_path):
    ctx = build_context(make_settings(), tmp_path / ".factory")
    three_runs(ctx.factory_dir)
    ctx.store.save(RunState(run_id="r3", repo="x", feature="export csv"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(ctx)),
                                 base_url="http://test") as c:
        h = (await c.get("/api/history")).json()
        u = (await c.get("/api/usage", params={"run": "current"})).json()
        a = (await c.get("/api/usage")).json()
    assert [r["run_id"] for r in h["runs"]] == ["r3", "r2", "r1"] and h["runs"][0]["current"]
    assert u["run_id"] == "r3" and a["run_id"] is None and len(a["models"]) == 2
    json.dumps(h)                                              # plain JSON all the way down


def test_run_started_carries_the_feature_request():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "backend" / "core" / "orchestrator.py").read_text(encoding="utf-8")
    assert 'emit("run_started", run_id=self.state.run_id, feature=feature' in src
