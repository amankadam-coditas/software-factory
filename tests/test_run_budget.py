"""The run budget, spend figures and per-task usage count the current run, not every run the
project has had (ledger.jsonl keeps them all)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import respx

from backend.app import build_context, create_app
from backend.models import LedgerEntry, RunState
from backend.proxy.ledger import Ledger
from backend.proxy.llm_proxy import BUDGET_CODE
from tests.conftest import make_settings
from tests.test_proxy import UP, body, call, sse

NOW = datetime.now(timezone.utc)


def row(minutes_ago: float, cost: float, task: str = "T-01") -> LedgerEntry:
    return LedgerEntry(ts=NOW - timedelta(minutes=minutes_ago), key="k", task_id=task,
                       stage="BUILD", tier="coding", model="m", prompt_tokens=10,
                       completion_tokens=1, cost_usd=cost, failovers=1)


def seed(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(r.model_dump_json() + "\n" for r in rows), encoding="utf-8")


def test_totals_and_task_usage_count_only_the_current_run(tmp_path):
    p = tmp_path / "ledger.jsonl"
    seed(p, row(120, 5.0), row(60, 1.0), row(5, 0.25), row(1, 0.5, "T-02"))
    led = Ledger(p, since=NOW - timedelta(minutes=10))
    t = led.totals()
    assert (t.calls, t.cost_usd, t.failovers) == (2, 0.75, 2)
    assert led.project_totals().cost_usd == 6.75 and led.project_totals().calls == 4
    # T-01 ran in an earlier run too; only this run's turns count
    assert led.task_usage("T-01").turns == 1 and led.task_usage("T-01").cost_usd == 0.25
    # no run yet: everything counts, as before
    assert Ledger(p).totals().cost_usd == 6.75


def test_begin_run_rescopes_and_new_rows_land_in_the_run(tmp_path):
    p = tmp_path / "ledger.jsonl"
    seed(p, row(30, 2.0))
    led = Ledger(p)
    assert led.totals().cost_usd == 2.0
    led.begin_run(NOW - timedelta(minutes=1))
    assert led.totals().calls == 0 and led.task_usage("T-01").turns == 0
    led.record(row(0, 0.1))
    assert led.totals().cost_usd == 0.1 and led.project_totals().cost_usd == 2.1
    # a naive timestamp is read as UTC, never a crash on comparison
    led.begin_run((NOW - timedelta(hours=1)).replace(tzinfo=None))
    assert led.totals().cost_usd == 2.1


def test_the_server_scopes_spend_to_the_saved_run(tmp_path):
    f = tmp_path / ".factory"
    seed(f / "ledger.jsonl", row(600, 9.0), row(2, 0.5))
    ctx = build_context(make_settings(), f)
    assert ctx.ledger.totals().cost_usd == 9.5                   # no saved run: everything
    ctx.store.save(RunState(run_id="r2", repo="x", feature="f",
                            started_at=NOW - timedelta(minutes=5)))
    ctx = build_context(make_settings(), f)                      # a restart with a saved run
    assert ctx.ledger.totals().cost_usd == 0.5


async def test_state_reports_run_spend_and_project_spend(tmp_path):
    f = tmp_path / ".factory"
    seed(f / "ledger.jsonl", row(600, 9.0), row(2, 0.5))
    ctx = build_context(make_settings(), f)
    ctx.store.save(RunState(run_id="r2", repo="x", feature="f", started_at=NOW - timedelta(minutes=5)))
    ctx.ledger.begin_run(NOW - timedelta(minutes=5))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(ctx)),
                                 base_url="http://test") as c:
        led = (await c.get("/api/state")).json()["ledger"]
    assert led["cost_usd"] == 0.5 and led["calls"] == 1
    assert led["project_cost_usd"] == 9.5 and led["project_calls"] == 2


@respx.mock(assert_all_mocked=False)
async def test_an_earlier_run_spending_the_budget_does_not_block_a_new_run(respx_mock, tmp_path):
    f = tmp_path / ".factory"
    seed(f / "ledger.jsonl", row(60, 5.0))                      # last run spent the whole budget
    c = build_context(make_settings(MAX_RUN_BUDGET_USD=1.0, RESERVE_FOR_CR_USD=0.0), f)
    c.proxy.backoff_base = 0.0
    respx_mock.post(UP).mock(side_effect=lambda req: sse())
    key = c.proxy.registry.issue("T-01", "BUILD", "coding")
    assert (await call(c, key, body())).json()["error"]["code"] == BUDGET_CODE
    c.ledger.begin_run(datetime.now(timezone.utc))              # the next run starts
    assert (await call(c, c.proxy.registry.issue("T-01", "BUILD", "coding"), body())).status_code == 200


async def test_orchestrator_scopes_the_ledger_on_run_and_resume(tmp_path):
    """run() and resume() hand the run's started_at to the ledger (CLI and API share them)."""
    from backend.core.orchestrator import Orchestrator

    calls = []

    class Led:
        def begin_run(self, since):
            calls.append(since)

    class Stop(Exception):
        pass

    class Git:
        repo = tmp_path

    from backend.state_store import StateStore
    store = StateStore(tmp_path / ".factory")
    orch = Orchestrator(make_settings(), store, Git(), ledger=Led())

    async def boom(*a, **k):
        raise Stop

    orch._drive = boom                                           # stop right after setup
    try:
        await orch.run("feature")
    except Stop:
        pass
    assert calls == [orch.state.started_at]
    try:
        await orch.resume()
    except Stop:
        pass
    assert calls[-1] == store.load().started_at and len(calls) == 2
