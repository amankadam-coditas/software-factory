"""M7: control-room API routes, the static UI, and the preflight / serve CLI commands."""
from __future__ import annotations

import asyncio
import json
import subprocess
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import run_factory
from backend import preflight
from backend.app import build_context, create_app
from backend.core.escalation import EscalationManager
from backend.models import LedgerEntry, RunState, Task
from tests.conftest import ROOT, make_fixture_repo, make_settings


def client_for(ctx) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(ctx)),
                             base_url="http://test")


# ---- static UI -----------------------------------------------------------------------------
async def test_index_serves_the_control_room(tmp_path):
    ctx = build_context(make_settings(), tmp_path / ".factory")
    async with client_for(ctx) as c:
        r = await c.get("/")
    assert r.status_code == 200 and "ForgeLine control room" in r.text


def test_ui_source_uses_exactly_the_routes_the_server_offers():
    src = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "frontend" / "src").rglob("*.ts*"))
    for route in ("/api/events", "/api/state", "/api/change-request", "/api/run", "/api/diff",
                  "/api/artifacts/", "/api/escalations/", "/api/tasks/", "/api/run/stop",
                  "/api/run/resume", "/api/history", "/api/usage"):
        assert route in src
    # model and repo text is only ever rendered as text
    assert "dangerouslySetInnerHTML" not in src and "innerHTML" not in src


def test_ui_listens_for_every_event_type_the_backend_emits():
    """EventSource drops named events nobody listens for, so a new emit() must reach the UI list."""
    import re
    emit = re.compile(r'(?:\bemit|_emit|_event|\blog|\.event)\(\s*"([a-z_]+)"|Event\(type="([a-z_]+)"')
    emitted = {a or b for p in (ROOT / "backend").rglob("*.py")
               for a, b in emit.findall(p.read_text(encoding="utf-8"))}
    ui = (ROOT / "frontend" / "src" / "lib" / "events.ts").read_text(encoding="utf-8")
    listed = set(re.findall(r'"([a-z_]+)"', ui.split("EVENT_TYPES = [", 1)[1].split("] as const", 1)[0]))
    assert {"task_failed_check", "agent_started", "commit"} <= emitted   # the scan itself works
    assert emitted - listed == set()


# ---- state ------------------------------------------------------------------------------------
async def test_state_reports_deadline_budget_telemetry_and_open_escalations(tmp_path):
    freeze = datetime.now(timezone.utc) + timedelta(minutes=30)
    s = make_settings(CODE_FREEZE_AT=freeze, TELEMETRY_URL="http://t.test/ping",
                      MAX_RUN_BUDGET_USD=3.0, RESERVE_FOR_CR_USD=1.0, DARK_FACTORY_MODE=False,
                      ESCALATION_TIMEOUT_SEC=30)
    ctx = build_context(s, tmp_path / ".factory")
    mgr = EscalationManager(s, ctx.store, ctx.factory_dir)
    ctx.extras["escalations"] = mgr
    waiter = asyncio.create_task(mgr.raise_("Which db?", "sqlite"))
    await asyncio.sleep(0.05)
    async with client_for(ctx) as c:
        st = (await c.get("/api/state")).json()
        assert st["stage"] == "IDLE" and st["running"] is False
        assert 1700 < st["deadline"]["seconds_to_freeze"] <= 1800
        assert st["budget"] == {"max_usd": 3.0, "reserve_usd": 1.0}
        assert st["telemetry"]["configured"] is True
        assert st["harness"]["name"] == "OpenCode" and st["harness"]["custom_bin"] in (True, False)
        assert [e["question"] for e in st["escalations"]] == ["Which db?"]
        r = await c.post(f"/api/escalations/{st['escalations'][0]['id']}/answer",
                         json={"response": "postgres"})
        assert r.status_code == 200
    res = await waiter
    assert res.response == "postgres" and not res.auto_resolved


async def test_state_carries_the_status_block(tmp_path):
    from backend.models import RunState
    ctx = build_context(make_settings(TEAM_NAME="grid"), tmp_path / ".factory")
    async with client_for(ctx) as c:
        assert (await c.get("/api/state")).json()["status_text"] is None
        ctx.store.save(RunState(run_id="r1", repo=str(tmp_path), feature="f", stage="BUILD",
                                commits=["a", "b"]))
        text = (await c.get("/api/state")).json()["status_text"]
    assert text.startswith("# status \u00b7 team grid") and "station:   build" in text
    assert "commits:   2 so far" in text


async def test_state_reports_the_last_test_run_or_none(tmp_path):
    from backend.models import Event
    ctx = build_context(make_settings(), tmp_path / ".factory")
    async with client_for(ctx) as c:
        assert (await c.get("/api/state")).json()["tests_last_run"] is None
        await ctx.store.emit(Event(type="test_run", data={"stage": "VERIFY", "task": "T-01", "n_passed": 3}))
        await ctx.store.emit(Event(type="test_run", data={"stage": "GATE", "n_passed": 5, "n_failed": 1}))
        await ctx.store.emit(Event(type="commit", data={"sha": "abc1234"}))
        last = (await c.get("/api/state")).json()["tests_last_run"]
    assert last["stage"] == "GATE" and last["n_passed"] == 5 and last["n_failed"] == 1 and last["ts"]


async def test_answering_an_unknown_escalation_is_404(tmp_path):
    s = make_settings()
    ctx = build_context(s, tmp_path / ".factory")
    ctx.extras["escalations"] = EscalationManager(s, ctx.store, ctx.factory_dir)
    async with client_for(ctx) as c:
        r = await c.post("/api/escalations/nope/answer", json={"response": "x"})
    assert r.status_code == 404


# ---- POST /api/run ------------------------------------------------------------------------------
class FakeOrch:
    def __init__(self) -> None:
        self.features: list[str] = []
        self.gate = asyncio.Event()

    async def run(self, feature: str) -> None:
        self.features.append(feature)
        await self.gate.wait()

    async def shutdown(self) -> None:
        self.gate.set()


async def test_run_starts_in_the_background_and_rejects_a_second_one(tmp_path, monkeypatch):
    work, _ = make_fixture_repo(tmp_path, "py_app")
    fake = FakeOrch()
    monkeypatch.setattr("backend.core.orchestrator.build_orchestrator",
                        lambda ctx, listen=True, **k: fake)
    ctx = build_context(make_settings(), tmp_path / "scratch" / ".factory")   # unbound server
    async with client_for(ctx) as c:
        assert (await c.post("/api/run", json={"feature": "  "})).status_code == 422
        assert (await c.post("/api/run", json={"feature": "x"})).status_code == 422   # no repo
        assert (await c.post("/api/run", json={"feature": "x", "repo": str(tmp_path)})).status_code == 422
        r = await c.post("/api/run", json={"feature": "add multiply", "repo": str(work)})
        assert r.status_code == 202
        await asyncio.sleep(0.05)
        assert fake.features == ["add multiply"]
        assert ctx.repo == work.resolve() and ctx.factory_dir == work.resolve() / ".factory"
        assert (await c.get("/api/state")).json()["running"] is True
        assert (await c.post("/api/run", json={"feature": "again"})).status_code == 409
        fake.gate.set()
        await asyncio.sleep(0.05)
        assert (await c.get("/api/state")).json()["running"] is False


async def test_run_in_a_server_bound_to_another_repo_is_refused(tmp_path):
    work, _ = make_fixture_repo(tmp_path / "a", "py_app")
    other, _ = make_fixture_repo(tmp_path / "b", "py_app")
    ctx = build_context(make_settings(), work / ".factory", repo=work)
    async with client_for(ctx) as c:
        r = await c.post("/api/run", json={"feature": "x", "repo": str(other)})
    assert r.status_code == 409


async def test_an_unfinished_run_must_be_resumed_not_restarted(tmp_path):
    work, _ = make_fixture_repo(tmp_path, "py_app")
    ctx = build_context(make_settings(), work / ".factory", repo=work)
    ctx.store.save(RunState(run_id="r1", repo=str(work), feature="f", stage="BUILD"))
    async with client_for(ctx) as c:
        r = await c.post("/api/run", json={"feature": "new"})
    assert r.status_code == 409 and "resume" in r.json()["detail"]


class StuckOrch:
    """Works until cancelled, like a real run mid-task."""
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.shut = False

    async def run(self, feature: str) -> None:
        self.calls.append("run")
        await asyncio.Event().wait()

    async def resume(self) -> None:
        self.calls.append("resume")
        await asyncio.Event().wait()

    async def shutdown(self) -> None:
        self.shut = True


async def test_a_run_can_be_stopped_and_resumed_from_the_ui(tmp_path, monkeypatch):
    work, _ = make_fixture_repo(tmp_path, "py_app")
    fake = StuckOrch()

    def build(ctx, listen=True, **k):
        ctx.extras["orchestrator"] = fake          # as the real builder does
        return fake
    monkeypatch.setattr("backend.core.orchestrator.build_orchestrator", build)
    ctx = build_context(make_settings(), work / ".factory", repo=work)
    async with client_for(ctx) as c:
        assert (await c.post("/api/run/stop")).status_code == 409           # nothing running
        assert (await c.post("/api/run/resume")).status_code == 409         # nothing to resume
        assert (await c.post("/api/run", json={"feature": "f"})).status_code == 202
        await asyncio.sleep(0.02)
        ctx.store.save(RunState(run_id="r1", repo=str(work), feature="f", stage="BUILD",
                                current_task_id="T-01"))
        st = (await c.get("/api/state")).json()
        assert st["running"] and st["stoppable"] and not st["resumable"]
        assert (await c.post("/api/run/resume")).status_code == 409         # already running
        r = await c.post("/api/run/stop")
        assert r.status_code == 200 and r.json()["stage"] == "BUILD" and fake.shut
        st = (await c.get("/api/state")).json()
        assert not st["running"] and st["resumable"] and not st["stoppable"]
        stopped = [e for e in ctx.store.recent() if e.type == "run_stopped"]
        assert stopped and stopped[-1].data["task"] == "T-01"
        r = await c.post("/api/run/resume")
        assert r.status_code == 202
        await asyncio.sleep(0.02)
        assert fake.calls == ["run", "resume"]
        assert (await c.get("/api/state")).json()["running"] is True
        await c.post("/api/run/stop")


async def test_an_ended_run_cannot_be_resumed_and_a_cli_run_cannot_be_stopped(tmp_path):
    work, _ = make_fixture_repo(tmp_path, "py_app")
    ctx = build_context(make_settings(), work / ".factory", repo=work)
    ctx.store.save(RunState(run_id="r1", repo=str(work), feature="f", stage="DONE"))
    async with client_for(ctx) as c:
        assert (await c.get("/api/state")).json()["resumable"] is False
        r = await c.post("/api/run/resume")
        assert r.status_code == 409 and "start a new one" in r.json()["detail"]
        ctx.extras["run_owner"] = "cli"
        assert (await c.get("/api/state")).json()["stoppable"] is False
        assert (await c.post("/api/run/stop")).status_code == 409


async def test_change_request_route_still_queues_text(tmp_path):
    ctx = build_context(make_settings(), tmp_path / ".factory")
    async with client_for(ctx) as c:
        assert (await c.post("/api/change-request", json={"text": " "})).status_code == 422
        r = await c.post("/api/change-request", json={"text": "make it 5xx-safe"})
    assert r.status_code == 200 and r.json()["operator_relayed"] is True


# ---- task detail ------------------------------------------------------------------------------------
async def test_task_detail_has_usage_its_own_events_and_the_commit_patch(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={"a.txt": "one\n"})
    (work / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "commit", "-qam", "feat(T-01): two"], check=True)
    sha = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], check=True,
                         capture_output=True, text=True).stdout.strip()
    ctx = build_context(make_settings(), work / ".factory", repo=work)
    t1 = Task(id="T-01", title="Add two", description="d", target_files=["a.txt"],
              test_targets=[], status="DONE", commit_sha=sha, pushed=True)
    t2 = Task(id="T-02", title="Later", description="d", target_files=[], test_targets=[])
    ctx.store.save(RunState(run_id="r1", repo=str(work), feature="f", stage="LISTEN", tasks=[t1, t2]))
    await ctx.store.event("task_status", task="T-01", status="RUNNING")
    await ctx.store.event("task_status", task="T-02", status="RUNNING")
    await ctx.store.event("commit", sha=sha, message="feat(T-01): two")   # names no task
    ctx.ledger.record(LedgerEntry(key="k", task_id="T-01", stage="BUILD", tier="coding", model="m",
                                  prompt_tokens=100, completion_tokens=20, cost_usd=0.5))
    async with client_for(ctx) as c:
        r = await c.get("/api/tasks/T-01")
        assert (await c.get("/api/tasks/T-99")).status_code == 404
    body = r.json()
    assert body["task"]["title"] == "Add two"
    assert body["usage"]["turns"] == 1 and body["usage"]["total_tokens"] == 120
    assert [e["data"]["task"] for e in body["events"]] == ["T-01"]
    assert body["diff_kind"] == "commit" and "+two" in body["diff"]


# ---- preflight --------------------------------------------------------------------------------------
def test_freeze_check_requires_future_and_timezone():
    now = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
    assert not preflight.check_freeze(make_settings(), now).ok                       # unset
    naive = make_settings(CODE_FREEZE_AT=datetime(2026, 12, 12, 12, 0))
    assert "timezone" in preflight.check_freeze(naive, now).detail
    past = make_settings(CODE_FREEZE_AT=now - timedelta(minutes=1))
    assert "past" in preflight.check_freeze(past, now).detail
    ok = make_settings(CODE_FREEZE_AT=now + timedelta(hours=2))
    assert preflight.check_freeze(ok, now).ok


def test_budget_check_needs_reserve_below_budget():
    assert preflight.check_budgets(make_settings(MAX_RUN_BUDGET_USD=2, RESERVE_FOR_CR_USD=0.5)).ok
    assert not preflight.check_budgets(make_settings(MAX_RUN_BUDGET_USD=1, RESERVE_FOR_CR_USD=1)).ok


def test_skills_check_compiles_the_sample_pack_and_survives_a_bad_dir(tmp_path):
    assert preflight.check_skills(ROOT / "skills" / "_sample_pack").ok
    bad = tmp_path / "pack"
    bad.mkdir()
    (bad / "forgeline_rules.yaml").write_text("rules: [unclosed", encoding="utf-8")
    res = preflight.check_skills(bad)
    assert not res.ok or "0 rule" in res.detail      # tolerated or reported, never raised


async def test_telemetry_check_fails_cleanly_when_unreachable():
    assert "not set" in (await preflight.check_telemetry(make_settings())).detail
    res = await preflight.check_telemetry(make_settings(TELEMETRY_URL="http://127.0.0.1:9/x"))
    assert not res.ok and "unreachable" in res.detail


async def test_telemetry_check_passes_on_2xx_and_fails_on_5xx(monkeypatch):
    sent: list[dict] = []

    class Fake(httpx.AsyncClient):
        def __init__(self, *a, **k):
            super().__init__(transport=httpx.MockTransport(self.handler), timeout=1)

        @staticmethod
        def handler(req: httpx.Request) -> httpx.Response:
            sent.append({"auth": req.headers.get("authorization"), "body": json.loads(req.content)})
            return httpx.Response(204 if req.url.path == "/ok" else 503)

    monkeypatch.setattr(preflight.httpx, "AsyncClient", Fake)
    ok = await preflight.check_telemetry(make_settings(TELEMETRY_URL="http://t.test/ok",
                                                      TELEMETRY_API_KEY="k"))
    bad = await preflight.check_telemetry(make_settings(TELEMETRY_URL="http://t.test/bad"))
    assert ok.ok and not bad.ok and "503" in bad.detail
    assert sent[0]["auth"] == "Bearer k" and sent[0]["body"]["preflight"] is True


async def test_push_dry_run_passes_then_fails_without_a_remote(tmp_path):
    work, _ = make_fixture_repo(tmp_path, "py_app")
    assert (await preflight.check_push(make_settings(), work)).ok
    res = await preflight.check_push(make_settings(GIT_REMOTE="nowhere"), work)
    assert not res.ok and res.detail


async def test_a_crashing_check_becomes_a_failed_check():
    async def boom():
        raise RuntimeError("kaput")

    res = await preflight._guard("x", boom)
    assert not res.ok and "kaput" in res.detail


def test_cli_preflight_exits_non_zero_when_telemetry_is_unreachable(tmp_path, monkeypatch, capsys):
    work, _ = make_fixture_repo(tmp_path, "py_app")
    s = make_settings(CODE_FREEZE_AT=datetime.now(timezone.utc) + timedelta(hours=1),
                      TELEMETRY_URL="http://127.0.0.1:9/x")

    async def ok(*_a, **_k):
        return preflight.Check("stub", True, "stubbed")

    monkeypatch.setattr("backend.config.get_settings", lambda: s)
    monkeypatch.setattr(preflight, "check_models", ok)
    monkeypatch.setattr(preflight, "check_opencode", ok)
    code = run_factory.main(["preflight", "--repo", str(work)])
    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL  telemetry" in out and "unreachable" in out
    assert "PASS  push dry-run" in out and "PASS  budgets" in out


def test_cli_preflight_passes_when_everything_does(tmp_path, monkeypatch, capsys):
    work, _ = make_fixture_repo(tmp_path, "py_app")
    s = make_settings(CODE_FREEZE_AT=datetime.now(timezone.utc) + timedelta(hours=1),
                      TELEMETRY_URL="http://t.test/ok")

    async def ok(*_a, **_k):
        return preflight.Check("stub", True, "stubbed")

    monkeypatch.setattr("backend.config.get_settings", lambda: s)
    for name in ("check_models", "check_opencode", "check_telemetry"):
        monkeypatch.setattr(preflight, name, ok)
    assert run_factory.main(["preflight", "--repo", str(work), "--json"]) == 0
    assert all(c["ok"] for c in json.loads(capsys.readouterr().out))


def test_cli_preflight_rejects_a_non_repo(tmp_path, capsys):
    assert run_factory.main(["preflight", "--repo", str(tmp_path)]) == 2


def test_serve_rejects_a_non_repo(tmp_path):
    assert run_factory.main(["serve", "--repo", str(tmp_path)]) == 2


# ---- projects + preflight ---------------------------------------------------------------------
async def test_projects_can_be_added_listed_switched_and_removed(tmp_path):
    a, _ = make_fixture_repo(tmp_path / "a", "py_app")
    b, _ = make_fixture_repo(tmp_path / "b", "py_app")
    reg_file = tmp_path / "projects.json"
    ctx = build_context(make_settings(), tmp_path / "scratch" / ".factory", projects_file=reg_file)
    async with client_for(ctx) as c:
        assert (await c.post("/api/projects", json={"path": str(tmp_path)})).status_code == 422   # not a repo
        assert (await c.post("/api/projects", json={"path": str(tmp_path / "nope")})).status_code == 422
        pa = (await c.post("/api/projects", json={"path": str(a)})).json()
        pb = (await c.post("/api/projects", json={"path": str(b)})).json()
        listing = (await c.get("/api/projects")).json()
        assert listing["active"] is None and {p["id"] for p in listing["projects"]} == {pa["id"], pb["id"]}
        assert all(p["exists"] and p["branch"] for p in listing["projects"])

        assert (await c.post(f"/api/projects/{pa['id']}/select")).status_code == 200
        assert ctx.repo == a.resolve() and ctx.factory_dir == a.resolve() / ".factory"
        assert (await c.post(f"/api/projects/{pb['id']}/select")).status_code == 200
        assert ctx.repo == b.resolve()
        listing = (await c.get("/api/projects")).json()
        assert [p["id"] for p in listing["projects"] if p["active"]] == [pb["id"]]
        assert (await c.get("/api/state")).json()["repo_bound"] is True

        assert (await c.post("/api/projects/zzz/select")).status_code == 404
        assert (await c.delete(f"/api/projects/{pa['id']}")).status_code == 200
        assert (await c.delete(f"/api/projects/{pa['id']}")).status_code == 404
    # the list survives a restart
    again = build_context(make_settings(), tmp_path / "s2" / ".factory", projects_file=reg_file)
    assert [p.id for p in again.extras["projects"].list()] == [pb["id"]]


async def test_switching_project_is_refused_while_a_run_is_active(tmp_path):
    a, _ = make_fixture_repo(tmp_path / "a", "py_app")
    b, _ = make_fixture_repo(tmp_path / "b", "py_app")
    ctx = build_context(make_settings(), a / ".factory", repo=a)
    pb = ctx.extras["projects"].add(b)
    ctx.extras["run_owner"] = "cli"
    async with client_for(ctx) as c:
        r = await c.post(f"/api/projects/{pb.id}/select")
    assert r.status_code == 409 and ctx.repo == a


async def test_preflight_endpoint_reports_each_check(tmp_path, monkeypatch):
    from backend import preflight

    work, _ = make_fixture_repo(tmp_path, "py_app")
    seen = {}

    async def fake(s, repo, **k):
        seen["repo"] = repo
        return [preflight.Check("models", True, "ok"), preflight.Check("push dry-run", False, "no origin")]

    monkeypatch.setattr(preflight, "run_preflight", fake)
    ctx = build_context(make_settings(), work / ".factory")
    p = ctx.extras["projects"].add(work)
    async with client_for(ctx) as c:
        assert (await c.post("/api/preflight")).status_code == 422          # nothing selected
        r = await c.post("/api/preflight", json={"project_id": p.id})
        assert (await c.post("/api/preflight", json={"project_id": "zzz"})).status_code == 404
    body = r.json()
    assert body["ok"] is False and [c["name"] for c in body["checks"]] == ["models", "push dry-run"]
    assert seen["repo"] == work.resolve()


async def test_validate_explains_why_a_folder_is_refused(tmp_path):
    work, _ = make_fixture_repo(tmp_path / "x", "py_app")
    (tmp_path / "plain").mkdir()
    sub = work / "src"
    sub.mkdir(exist_ok=True)
    (tmp_path / "file.txt").write_text("x")
    ctx = build_context(make_settings(), tmp_path / "scratch" / ".factory")

    async def check(path):
        return (await c.post("/api/projects/validate", json={"path": str(path)})).json()

    async with client_for(ctx) as c:
        ok = await check(work)
        assert ok["valid"] is True and ok["path"] == str(work.resolve())
        assert "does not exist" in (await check(tmp_path / "nope"))["reason"]
        assert "not a folder" in (await check(tmp_path / "file.txt"))["reason"]
        assert "not a git repository" in (await check(tmp_path / "plain"))["reason"]
        inside = await check(sub)
        assert not inside["valid"] and "inside the repository" in inside["reason"]
        assert (await c.post("/api/projects", json={"path": str(tmp_path / "plain")})).status_code == 422


async def test_native_folder_dialog_result_is_validated(tmp_path, monkeypatch):
    work, _ = make_fixture_repo(tmp_path / "x", "py_app")
    plain = tmp_path / "plain"
    plain.mkdir()
    ctx = build_context(make_settings(), tmp_path / "scratch" / ".factory")
    answers = iter([str(work), str(plain), None])
    monkeypatch.setattr("backend.app.pick_folder", lambda title: next(answers))
    async with client_for(ctx) as c:
        good = (await c.post("/api/fs/pick", json={"kind": "repo"})).json()
        assert good["validation"]["valid"] is True
        denied = (await c.post("/api/fs/pick", json={"kind": "repo"})).json()
        assert denied["path"] == str(plain) and denied["validation"]["valid"] is False
        cancelled = (await c.post("/api/fs/pick", json={"kind": "repo"})).json()
        assert cancelled["cancelled"] is True and cancelled["validation"] is None


async def test_native_folder_dialog_unavailable_is_a_clear_error(tmp_path, monkeypatch):
    def boom(title):
        raise RuntimeError("no native folder dialog is available on this system; paste the path instead")

    monkeypatch.setattr("backend.app.pick_folder", boom)
    ctx = build_context(make_settings(), tmp_path / "scratch" / ".factory")
    async with client_for(ctx) as c:
        r = await c.post("/api/fs/pick", json={"kind": "repo"})
    assert r.status_code == 501 and "paste the path" in r.json()["detail"]


async def test_clone_a_remote_url_into_a_project(tmp_path):
    import subprocess

    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    src, _ = make_fixture_repo(tmp_path / "src", "py_app")
    subprocess.run(["git", "-C", str(src), "push", "-q", str(origin), "HEAD:main"], check=True)
    ctx = build_context(make_settings(), tmp_path / "scratch" / ".factory")
    url = origin.as_uri()
    async with client_for(ctx) as c:
        assert (await c.post("/api/projects/clone", json={"url": "--upload-pack=x"})).status_code == 422
        assert (await c.post("/api/projects/clone", json={"url": "not a url"})).status_code == 422
        r = await c.post("/api/projects/clone", json={"url": url, "parent": str(tmp_path / "ws")})
        assert r.status_code == 201 and r.json()["cloned"] is True
        assert (tmp_path / "ws" / "origin" / ".git").exists()
        again = await c.post("/api/projects/clone", json={"url": url, "parent": str(tmp_path / "ws")})
        assert again.json()["cloned"] is False and again.json()["id"] == r.json()["id"]
        bad = await c.post("/api/projects/clone", json={"url": (tmp_path / "nope.git").as_uri(), "parent": str(tmp_path / "ws")})
        assert bad.status_code == 422 and "clone failed" in bad.json()["detail"]
        assert len((await c.get("/api/projects")).json()["projects"]) == 1


def test_cli_export_writes_a_bundle_outside_factory(tmp_path, capsys):
    import zipfile
    import run_factory
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory" / "QA_REPORT.json").write_text("{}", encoding="utf-8")
    out = tmp_path / "out" / "run.zip"
    assert run_factory.main(["export", "--repo", str(tmp_path), "--out", str(out)]) == 0
    assert zipfile.ZipFile(out).namelist() == ["QA_REPORT.json"]
    assert run_factory.main(["export", "--repo", str(tmp_path),
                             "--out", str(tmp_path / ".factory" / "x.zip")]) == 2
