"""Factory Floor protocol: pipeline first, then heartbeats and stage changes, `done` once the
feature ships, running totals per model, no stale replays, and a rate limit."""
from __future__ import annotations

import json

import httpx
import pytest

from backend.adapters.telemetry import FLOOR_STAGES, TelemetryReporter, public_repo_url
from backend.models import Event, LedgerEntry, RunState, Task
from backend.proxy.ledger import Ledger
from tests.conftest import make_settings


class Floor:
    """Mock Factory Floor: records every JSON body; `codes` scripts the replies."""
    def __init__(self) -> None:
        self.bodies: list[dict] = []
        self.headers: list[httpx.Headers] = []
        self.codes: list[int] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(req.content))
        self.headers.append(req.headers)
        return httpx.Response(self.codes.pop(0) if self.codes else 202)


def make_state(tmp_path, **kw) -> RunState:
    base = dict(run_id="r1", repo=str(tmp_path), feature="f", stage="BUILD",
                tasks=[Task(id="T-01", title="Add stats endpoint", description="d", target_files=["a.ts"], test_targets=[], status="DONE"),
                       Task(id="T-02", title="Add stats page", description="d", target_files=["b.tsx"], test_targets=[], status="RUNNING")],
                current_task_id="T-02", tests_current_passed=41, tests_current_failed=3,
                human_interventions=2)
    base.update(kw)
    return RunState(**base)


@pytest.fixture
def floor():
    return Floor()


def make_reporter(tmp_path, floor, state, ledger=None, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(floor))
    s = make_settings(TELEMETRY_URL="http://floor.test:8787/v1/events", TELEMETRY_API_KEY="ft_x",
                      TELEMETRY_FORMAT="factory_floor", TELEMETRY_MIN_GAP_SEC=0, **kw)
    holder = {"st": state}
    rep = TelemetryReporter(s, tmp_path / ".factory", None, ledger, lambda: holder["st"],
                            client=client)
    return rep, holder, client


async def test_first_message_is_pipeline_then_heartbeats(tmp_path, floor):
    rep, _h, client = make_reporter(tmp_path, floor, make_state(tmp_path))
    assert await rep.send("heartbeat") and await rep.send("heartbeat")
    first, second = floor.bodies
    assert first["type"] == "pipeline" and first["stages"] == FLOOR_STAGES
    assert second["type"] == "heartbeat"
    assert first["stage"] == "build" and first["status"] == "working"
    assert first["now"] == "Building task 2/2: Add stats page"
    assert first["progress"] == {"done": 1, "total": 2}
    assert first["tests"] == {"passed": 41, "failed": 3}
    assert first["human_interventions"] == 2
    assert floor.headers[0]["authorization"] == "Bearer ft_x"
    assert floor.headers[0]["content-type"].startswith("application/json")
    await client.aclose()


async def test_stage_change_and_human_input_types(tmp_path, floor):
    rep, h, client = make_reporter(tmp_path, floor, make_state(tmp_path))
    await rep.send("heartbeat")
    h["st"] = make_state(tmp_path, stage="QA")
    await rep.send("stage_change+commit")
    h["st"] = make_state(tmp_path, stage="WAITING_FOR_HUMAN",
                         human_inputs=[{"kind": "escalation_answer", "summary": "keep the old route"}])
    await rep.send("human_input")
    assert [b["type"] for b in floor.bodies] == ["pipeline", "stage_change", "human_intervention"]
    assert floor.bodies[1]["stage"] == "qa"
    assert floor.bodies[2]["status"] == "waiting_on_human"
    assert "stage" not in floor.bodies[2]          # not one of the stages: keeps the last
    assert floor.bodies[2]["message"] == "escalation_answer: keep the old route"
    await client.aclose()


async def test_done_once_when_shipped_then_working_again_for_a_new_issue(tmp_path, floor):
    rep, h, client = make_reporter(tmp_path, floor, make_state(tmp_path))
    await rep.send("heartbeat")
    h["st"] = make_state(tmp_path, stage="LISTEN", last_pushed_sha="abcdef123456")
    await rep.send("stage_change")
    await rep.send("heartbeat")
    h["st"] = make_state(tmp_path, stage="PLAN")
    await rep.send("cr_received+stage_change")
    h["st"] = make_state(tmp_path, stage="LISTEN")
    await rep.send("stage_change")
    types = [(b["type"], b["status"]) for b in floor.bodies]
    assert types == [("pipeline", "working"), ("done", "done"), ("heartbeat", "done"),
                     ("stage_change", "working"), ("done", "done")]
    assert floor.bodies[1]["stage"] == "done"
    assert "main at abcdef1" in floor.bodies[1]["message"]
    await client.aclose()


async def test_a_failed_run_reports_blocked_never_done(tmp_path, floor):
    rep, h, client = make_reporter(tmp_path, floor,
                                   make_state(tmp_path, stage="FAILED", error="plan rejected"))
    await rep.send("heartbeat")
    await rep.send("run_end")
    assert [(b["type"], b["status"]) for b in floor.bodies] == [("pipeline", "blocked"),
                                                                 ("heartbeat", "blocked")]
    assert floor.bodies[1]["now"].startswith("Stopped: plan rejected")
    h["st"] = make_state(tmp_path, stage="DONE")             # frozen with work shipped
    await rep.send("run_end")
    assert floor.bodies[2]["type"] == "done"
    await client.aclose()


async def test_lost_done_is_retried_as_done_and_nothing_is_replayed(tmp_path, floor):
    rep, h, client = make_reporter(tmp_path, floor, make_state(tmp_path))
    await rep.send("heartbeat")
    floor.codes = [500, 500]
    await rep.send("heartbeat")                   # lost: not queued
    h["st"] = make_state(tmp_path, stage="LISTEN")
    assert not await rep.send("stage_change")     # the done is lost too
    assert await rep.send("heartbeat")
    assert [b["type"] for b in floor.bodies] == ["pipeline", "heartbeat", "done", "done"]
    assert not (tmp_path / ".factory" / "telemetry_outbox.jsonl").exists()
    await client.aclose()


async def test_bad_request_problems_are_kept_for_the_operator(tmp_path):
    def handler(req):
        return httpx.Response(400, json={"problems": ["stage not in stages"]})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    s = make_settings(TELEMETRY_URL="http://floor.test/v1/events", TELEMETRY_FORMAT="factory_floor",
                      TELEMETRY_MIN_GAP_SEC=0)
    st = make_state(tmp_path)
    rep = TelemetryReporter(s, tmp_path / ".factory", None, None, lambda: st, client=client)
    assert not await rep.send("heartbeat")
    assert "stage not in stages" in rep.last_error
    await client.aclose()


async def test_usage_is_running_totals_per_model(tmp_path, floor):
    ledger = Ledger(tmp_path / "ledger.jsonl")
    for model, p, c in [("qwen3-coder-next", 1000, 100), ("qwen3-coder-next", 500, 50),
                        ("fast-model", 10, 5)]:
        ledger.record(LedgerEntry(key="k", task_id="T-01", stage="BUILD", tier="coding",
                                  model=model, prompt_tokens=p, completion_tokens=c,
                                  cached_tokens=7))
    rep, _h, client = make_reporter(tmp_path, floor, make_state(tmp_path), ledger=ledger)
    await rep.send("heartbeat")
    usage = floor.bodies[0]["usage"]
    assert usage["llm_calls"] == 3
    assert usage["by_model"] == [
        {"model": "fast-model", "input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 7},
        {"model": "qwen3-coder-next", "input_tokens": 1500, "output_tokens": 150,
         "cache_read_tokens": 14}]
    await client.aclose()


async def test_messages_respect_the_minimum_gap(tmp_path, floor, monkeypatch):
    rep, _h, client = make_reporter(tmp_path, floor, make_state(tmp_path))
    rep.settings.TELEMETRY_MIN_GAP_SEC = 2.5
    slept: list[float] = []

    async def fake_sleep(s):
        slept.append(s)
    monkeypatch.setattr("backend.adapters.telemetry.asyncio.sleep", fake_sleep)
    await rep.send("heartbeat")
    await rep.send("heartbeat")
    assert len(slept) == 1 and 2.0 < slept[0] <= 2.5
    await client.aclose()


async def test_agents_active_follows_agent_events(tmp_path, floor):
    rep, _h, client = make_reporter(tmp_path, floor, make_state(tmp_path))
    rep._count_agents(Event(type="agent_started", data={}))
    rep._count_agents(Event(type="agent_started", data={}))
    rep._count_agents(Event(type="agent_finished", data={}))
    await rep.send("heartbeat")
    assert floor.bodies[0]["agents_active"] == 1
    await client.aclose()


def test_public_repo_url_strips_credentials():
    assert public_repo_url("https://x-access-token:ghp_abc@github.com/o/r.git\n") == \
        "https://github.com/o/r"
    assert public_repo_url("git@github.com:o/r.git") == "https://github.com/o/r"
    assert public_repo_url("C:/scratch/origin.git") == ""


async def test_repo_link_comes_from_the_remote_without_secrets(tmp_path, floor):
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin",
                    "https://user:secret@github.com/team/app.git"], check=True)
    rep, _h, client = make_reporter(tmp_path, floor, make_state(tmp_path))
    await rep.send("heartbeat")
    assert floor.bodies[0]["links"] == {"repo": "https://github.com/team/app"}
    assert "secret" not in json.dumps(floor.bodies[0])
    await client.aclose()


async def test_preflight_sends_a_valid_pipeline_message():
    import respx
    from backend import preflight
    with respx.mock:
        route = respx.post("http://floor.test/v1/events").mock(
            return_value=httpx.Response(202))
        res = await preflight.check_telemetry(make_settings(
            TELEMETRY_URL="http://floor.test/v1/events", TELEMETRY_API_KEY="ft_x",
            TELEMETRY_FORMAT="factory_floor"))
        body = json.loads(route.calls[0].request.content)
    assert res.ok and body["type"] == "pipeline" and body["stages"] == FLOOR_STAGES
    assert body["stage"] in body["stages"]
