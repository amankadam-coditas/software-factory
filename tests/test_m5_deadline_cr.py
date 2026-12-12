"""M5: deadline governor, change-request queue, delta planning, interruption and lockdown."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from backend.adapters.change_request import ChangeRequestQueue, drop_in_inbox
from backend.app import build_context, create_app
from backend.core.deadline import DeadlineGovernor
from backend.core.git_manager import GitManager
from backend.core.orchestrator import Orchestrator
from backend.core.planner import DeltaContext, check_delta, next_task_id
from backend.adapters.skills import CompiledStandards
from backend.models import DeadlinePhase, DeltaPlanOutput, RunState, Task
from backend.state_store import StateStore
from tests.conftest import git, make_settings
from tests.test_m4_loop import (FEATURE, OPS, build_step, harness, plan_json,  # noqa: F401
                                prompt_of, quick_scout, remote_log)

T0 = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, t: datetime) -> None:
        self.t = t

    def __call__(self) -> datetime:
        return self.t


def governor(minutes_to_freeze: float, *, margin: int = 5, reserve: int = 20,
             cr_expected: bool = True) -> tuple[DeadlineGovernor, Clock]:
    clock = Clock(T0)
    g = DeadlineGovernor(T0 + timedelta(minutes=minutes_to_freeze), margin, reserve,
                         cr_expected, clock)
    return g, clock


# ---- deadline governor -------------------------------------------------------------
def test_phase_boundaries_at_25_15_8_minutes_before_effective_freeze():
    g, clock = governor(60, margin=5)            # effective freeze at T0 + 55 min
    def at(minutes_left: float) -> DeadlinePhase:
        clock.t = T0 + timedelta(minutes=55 - minutes_left)
        return g.phase()
    assert at(30) == DeadlinePhase.NORMAL
    assert at(25.01) == DeadlinePhase.NORMAL
    assert at(25) == DeadlinePhase.LEAN
    assert at(15.01) == DeadlinePhase.LEAN
    assert at(15) == DeadlinePhase.WRAP_UP
    assert at(8.01) == DeadlinePhase.WRAP_UP
    assert at(8) == DeadlinePhase.LOCKDOWN
    assert at(-3) == DeadlinePhase.LOCKDOWN
    clock.t = T0
    assert g.seconds_to_freeze() == 3600          # to the real freeze, not the effective one


def test_no_freeze_is_always_normal():
    g = DeadlineGovernor(None, 5, 20, True, lambda: T0)
    assert g.phase() == DeadlinePhase.NORMAL
    assert all(g.may_start(w) for w in ("task", "qa", "qa_extra", "compliance_review",
                                        "compliance_fix", "cr_task"))
    assert g.max_fix_retries(2) == 2


def test_thresholds_come_from_settings():
    from backend.config import Settings
    s = Settings(_env_file=None, CODE_FREEZE_AT=T0 + timedelta(minutes=60), SAFETY_MARGIN_MIN=0,
                 LEAN_MIN=40, WRAP_UP_MIN=20, LOCKDOWN_MIN=5)
    clock = Clock(T0)
    g = DeadlineGovernor.from_settings(s, clock)
    clock.t = T0 + timedelta(minutes=19)            # 41 min left
    assert g.phase() == DeadlinePhase.NORMAL
    clock.t = T0 + timedelta(minutes=21)            # 39 min left
    assert g.phase() == DeadlinePhase.LEAN
    clock.t = T0 + timedelta(minutes=41)            # 19 min left
    assert g.phase() == DeadlinePhase.WRAP_UP
    clock.t = T0 + timedelta(minutes=56)            # 4 min left
    assert g.phase() == DeadlinePhase.LOCKDOWN


def test_thresholds_out_of_order_rejected():
    with pytest.raises(ValueError):
        DeadlineGovernor(None, 5, 20, True, lambda: T0, lean_min=10, wrap_up_min=15,
                         lockdown_min=8)


def test_naive_freeze_rejected():
    with pytest.raises(ValueError):
        DeadlineGovernor(datetime(2026, 12, 12, 10, 0), 5, 20, True)


def test_optional_work_refused_inside_cr_reserve_window():
    # Effective freeze in 60 min, WRAP_UP in 45; with a 20-minute reserve the window
    # opens 25 minutes from now.
    g, clock = governor(65, margin=5, reserve=20)
    clock.t = T0 + timedelta(minutes=10)          # 50 min left: outside the window
    assert g.may_start("qa_extra") and g.may_start("compliance_fix")
    clock.t = T0 + timedelta(minutes=24)          # 21 min to WRAP_UP: still outside
    assert g.may_start("qa_extra")
    clock.t = T0 + timedelta(minutes=26)          # 34 min left, 19 to WRAP_UP: inside
    assert g.phase() == DeadlinePhase.NORMAL
    assert not g.may_start("qa_extra") and not g.may_start("compliance_fix")
    assert g.may_start("task") and g.may_start("qa") and g.may_start("cr_task")
    g.note_cr_received()                          # once the CR is in, the reserve is free
    assert g.may_start("qa_extra") and g.may_start("compliance_fix")


def test_cr_reserve_off_when_no_cr_expected():
    g, clock = governor(65, reserve=20, cr_expected=False)
    clock.t = T0 + timedelta(minutes=26)
    assert g.may_start("qa_extra")


def test_lean_wrap_up_lockdown_rules():
    g, clock = governor(60, margin=5, cr_expected=False)
    clock.t = T0 + timedelta(minutes=55 - 20)    # LEAN
    assert g.phase() == DeadlinePhase.LEAN
    assert g.may_start("cr_task") and g.may_start("task") and g.may_start("qa")
    assert not g.may_start("compliance_review") and not g.may_start("qa_extra")
    assert g.max_fix_retries(2) == 1
    clock.t = T0 + timedelta(minutes=55 - 12)    # WRAP_UP
    assert not g.may_start("cr_task") and not g.may_start("task")
    assert g.max_fix_retries(2) == 0
    clock.t = T0 + timedelta(minutes=55 - 5)     # LOCKDOWN
    assert not any(g.may_start(w) for w in ("task", "qa", "cr_task"))


async def test_watch_reports_each_transition_once_and_never_goes_back():
    g, clock = governor(60, margin=5)
    seen: list[tuple[str, str]] = []
    w = asyncio.create_task(g.watch(lambda a, b: seen.append((a.value, b.value)), 0.01))
    await asyncio.sleep(0.05)
    clock.t = T0 + timedelta(minutes=55 - 20)
    await asyncio.sleep(0.05)
    clock.t = T0 + timedelta(minutes=55 - 5)
    await asyncio.sleep(0.05)
    clock.t = T0                                  # clock jumps back: no un-freezing
    await asyncio.sleep(0.05)
    w.cancel()
    assert seen == [("NORMAL", "LEAN"), ("LEAN", "LOCKDOWN")]


# ---- change-request queue -------------------------------------------------------------
async def test_inbox_file_becomes_cr_and_is_moved(tmp_path):
    q = ChangeRequestQueue(tmp_path / ".factory")
    inbox = tmp_path / ".factory" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "change.md").write_text("Rename `add` to `plus`.\n", encoding="utf-8")
    (inbox / "ignored.json").write_text("{}", encoding="utf-8")
    seen = []
    q.add_listener(seen.append)
    crs = await q.scan_inbox()
    assert len(crs) == 1 and crs[0].channel == "inbox" and crs[0].operator_relayed
    assert crs[0].id == "cr-1" and seen == crs
    assert not (inbox / "change.md").exists()
    assert (inbox / "processed" / "change.md").exists()
    assert (inbox / "ignored.json").exists()
    assert [c.id for c in q.pending()] == ["cr-1"]
    # Persisted: a new queue (after a crash) still knows it.
    assert [c.text for c in ChangeRequestQueue(tmp_path / ".factory").all()] == \
        ["Rename `add` to `plus`."]


async def test_duplicate_cr_ignored(tmp_path):
    q = ChangeRequestQueue(tmp_path / ".factory")
    a = await q.submit("Add a  `reset` flag.", "http", operator_relayed=True)
    b = await q.submit("  add a `RESET`\nflag. ", "inbox", operator_relayed=True)
    assert a.id == b.id and len(q.all()) == 1
    c = await q.submit("Something else entirely.", "poller", operator_relayed=False)
    assert c.id == "cr-2" and q.operator_relayed_count == 1


async def test_cli_drop_and_watch_inbox(tmp_path):
    factory = tmp_path / ".factory"
    q = ChangeRequestQueue(factory)
    path = drop_in_inbox(factory, "Return 404 for a missing `item_id`.")
    assert path.suffix == ".md" and path.parent.name == "inbox"
    watcher = asyncio.create_task(q.watch_inbox(interval_s=0.05))
    for _ in range(100):
        await asyncio.sleep(0.02)
        if q.all():
            break
    watcher.cancel()
    assert q.all()[0].text == "Return 404 for a missing `item_id`."
    assert not list(path.parent.glob("*.md"))


def test_cli_cr_command(tmp_path):
    import run_factory
    (tmp_path / ".git").mkdir()
    assert run_factory.main(["cr", "--repo", str(tmp_path), "--text", "Use `snake_case`."]) == 0
    files = list((tmp_path / ".factory" / "inbox").glob("*.md"))
    assert len(files) == 1 and "snake_case" in files[0].read_text(encoding="utf-8")


async def test_http_change_request_endpoint(tmp_path):
    ctx = build_context(make_settings(), tmp_path / ".factory")
    app = create_app(ctx)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test") as client:
        r = await client.post("/api/change-request",
                              json={"text": "Add `limit` param.", "operator_relayed": True})
        assert r.status_code == 200 and r.json()["id"] == "cr-1"
        assert r.json()["channel"] == "http"
        r = await client.post("/api/change-request", json={"text": "  "})
        assert r.status_code == 422
    assert ctx.extras["crs"].pending()[0].text == "Add `limit` param."


# ---- delta plan validation ------------------------------------------------------------
def _task(tid: str, **kw) -> Task:
    base = dict(id=tid, title="t", description="d", target_files=["calc/ops.py"],
                test_targets=["tests/test_new.py"])
    base.update(kw)
    return Task(**base)


def test_check_delta_rejects_reused_ids_original_tests_and_missing_tokens():
    from backend.core.contract_tokens import extract
    st = RunState(run_id="r", repo=".", feature="f", tasks=[_task("T-01"), _task("T-02")])
    ctx = DeltaContext(st, git_log="", factory_tests=["tests/test_multiply.py"],
                       original_tests={"tests/test_ops.py"})
    assert next_task_id(st.tasks) == "T-03"
    tokens = extract("Add `modulo(a, b)`.", "cr-1")
    out = DeltaPlanOutput(
        feature_summary="s", scope_in=[], scope_out=[], acceptance=[], contracts=["nothing"],
        tasks=[_task("T-02"), _task("T-03", target_files=["tests/test_ops.py"],
                                     depends_on=["T-09"])],
        factory_tests_to_update=["tests/test_ops.py"])
    errors = "\n".join(check_delta(out, tokens, ctx, 6))
    assert "already used" in errors
    assert "original repository tests ['tests/test_ops.py']" in errors
    assert "factory_tests_to_update lists original" in errors
    assert "T-09" in errors
    assert "modulo(a, b)" in errors


# ---- orchestrator: shared helpers ------------------------------------------------------
MODULO = "\n\ndef modulo(a: float, b: float) -> float:\n    return a % b\n"
CR_TEXT = "Also add `modulo(a, b)` to calc/ops.py, with tests. `power(a, b)` is no longer needed."


def ops_src(*names: str, modulo: bool = False) -> str:
    from tests.test_m4_loop import ops_with
    return ops_with(*names) + (MODULO if modulo else "")


def modulo_step(*names: str) -> dict:
    return {"writes": {"calc/ops.py": ops_src(*names, modulo=True),
                       "tests/test_modulo.py": "from calc.ops import modulo\n\n\n"
                       "def test_modulo():\n    assert modulo(7, 3) == 1\n"},
            "text": "Added modulo."}


def delta_json(tasks: list[dict], cancel: list[str] | None = None) -> str:
    base = json.loads(plan_json().split("```json\n")[1].split("\n```")[0])
    obj = {k: base[k] for k in ("feature_summary", "scope_in", "scope_out", "acceptance",
                                "standards_matrix", "assumptions")}
    obj["contracts"] = base["contracts"] + [CR_TEXT]
    obj["acceptance"].append({"id": "AC-4", "given": "two numbers", "when": "modulo is called",
                              "then": "the remainder is returned"})
    obj["assumptions"] = ["modulo follows Python semantics"]
    obj["tasks"] = tasks
    obj["cancel_task_ids"] = cancel or []
    return "Updated plan:\n```json\n" + json.dumps(obj) + "\n```"


def modulo_task(tid: str = "T-04", deps: list[str] | None = None) -> dict:
    return {"id": tid, "title": "Add modulo", "description": "Add `modulo(a, b)`.",
            "depends_on": deps or [], "target_files": ["calc/ops.py", "tests/test_modulo.py"],
            "contract_tokens": ["modulo(a, b)"], "acceptance_ref": ["AC-4"],
            "test_targets": ["tests/test_modulo.py"]}


def make_orch(h, **kw) -> Orchestrator:
    git_ = GitManager(h.work, "origin", "main", emit=None)
    store = StateStore(h.work / ".factory")
    return Orchestrator(h.settings, store, git_, scout_fn=quick_scout,
                        standards=CompiledStandards(), watch_interval_s=0.05,
                        inbox_interval_s=0.05, listen_heartbeat_s=0.2, **kw)


def hook_events(orch: Orchestrator, fn) -> list:
    seen: list = []
    orig = orch.store.emit_nowait

    def emit(ev):
        orig(ev)
        seen.append(ev)
        fn(ev)
    orch.store.emit_nowait = emit           # type: ignore[method-assign]
    return seen


def is_status(ev, task: str, status: str) -> bool:
    return ev.type == "task_status" and ev.data.get("task") == task and \
        ev.data.get("status") == status


def agents(h) -> list[str]:
    return [c["argv"][c["argv"].index("--agent") + 1] for c in h.calls()]


# ---- orchestrator: deadline --------------------------------------------------------------
async def test_wrap_up_stops_new_tasks_then_lockdown_ends_green_and_pushed(harness):
    h = harness
    g, clock = governor(15 + 5 + 10, margin=5, cr_expected=False)   # 25 min left: LEAN
    h.set_script([{"text": plan_json()}, build_step("multiply"),
                  build_step("multiply", "divide")])
    orch = make_orch(h, governor=g, listen=True)

    def on(ev):
        if is_status(ev, "T-01", "DONE"):
            clock.t = T0 + timedelta(minutes=25 - 14)               # WRAP_UP
        if ev.type == "stage_changed" and ev.data["stage"] == "LISTEN":
            def lock() -> None:
                clock.t = T0 + timedelta(minutes=25 - 7)            # LOCKDOWN
            asyncio.get_running_loop().call_later(0.3, lock)
    seen = hook_events(orch, on)
    await asyncio.wait_for(orch.run(FEATURE), 120)
    st = orch.store.load()
    assert st.error is None, st.error
    assert st.stage == "DONE" and st.finished
    assert [t.status for t in st.tasks] == ["DONE", "PENDING", "PENDING"]
    phases = [e.data["phase"] for e in seen if e.type == "phase_changed"]
    assert phases == ["WRAP_UP", "LOCKDOWN"]
    assert any(e.type == "deadline_stop" and e.data.get("task") == "T-02" for e in seen)
    assert any(e.type == "run_frozen" for e in seen)
    head = git(h.work, "rev-parse", "HEAD")
    assert git(h.bare, "rev-parse", "main") == head == st.last_pushed_sha
    assert remote_log(h.bare)[0] == "feat(T-01): Add multiply"
    assert git(h.work, "status", "--porcelain") == ""
    assert agents(h).count("build") == 1


async def test_lockdown_mid_task_kills_worker_and_resets_to_last_green(harness):
    h = harness
    g, clock = governor(60, margin=5, cr_expected=False)
    h.set_script([{"text": plan_json()}, build_step("multiply"),
                  {"writes": {"calc/ops.py": "BROKEN = (\n"}, "text": "half"},
                  build_step("multiply", "divide", sleep=60)])
    orch = make_orch(h, governor=g, listen=True)
    state = {"n": 0}

    def on(ev):
        if is_status(ev, "T-02", "RUNNING"):
            state["n"] += 1
            if state["n"] == 2:                                     # the slow fix attempt
                clock.t = T0 + timedelta(minutes=50)
    hook_events(orch, on)
    started = asyncio.get_running_loop().time()
    await asyncio.wait_for(orch.run(FEATURE), 120)
    assert asyncio.get_running_loop().time() - started < 50        # did not wait for the agent
    st = orch.store.load()
    assert st.stage == "DONE" and st.deadline_phase == "LOCKDOWN"
    assert st.task("T-01").status == "DONE" and st.task("T-02").status == "SKIPPED"
    assert "lockdown" in " ".join(st.task("T-02").notes)
    ops = (h.work / "calc" / "ops.py").read_text(encoding="utf-8")
    assert "def multiply" in ops and "BROKEN" not in ops and "def divide" not in ops
    assert git(h.work, "status", "--porcelain") == ""
    assert git(h.bare, "rev-parse", "main") == git(h.work, "rev-parse", "HEAD") == \
        st.task("T-01").commit_sha


async def test_freeze_already_past_on_start_only_confirms_push(harness):
    h = harness
    g, _ = governor(3, margin=5, cr_expected=False)
    h.set_script([{"text": plan_json()}])
    orch = make_orch(h, governor=g, listen=True)
    await asyncio.wait_for(orch.run(FEATURE), 60)
    st = orch.store.load()
    assert st.stage == "DONE" and st.tasks == []
    assert h.calls() == []
    assert git(h.bare, "rev-parse", "main") == git(h.work, "rev-parse", "HEAD")


# ---- orchestrator: change requests ---------------------------------------------------------
async def test_early_cr_interrupts_running_task_and_is_absorbed(harness):
    h = harness
    h.set_script([{"text": plan_json()},
                  build_step("multiply", sleep=30),                    # interrupted
                  {"text": delta_json([modulo_task()])},               # delta plan for cr-1
                  build_step("multiply"), build_step("multiply", "divide"),
                  build_step("multiply", "divide", "power"),
                  modulo_step("multiply", "divide", "power")])
    orch = make_orch(h)
    fired = {"done": False}

    def on(ev):
        if is_status(ev, "T-01", "RUNNING") and not fired["done"]:
            fired["done"] = True
            asyncio.get_running_loop().call_later(
                1.0, lambda: asyncio.ensure_future(orch.crs.submit(CR_TEXT, "http", True)))
    seen = hook_events(orch, on)
    await asyncio.wait_for(orch.run(FEATURE), 180)
    st = orch.store.load()
    assert st.error is None, st.error
    assert any(e.type == "task_interrupted" and e.data["task"] == "T-01" for e in seen)
    assert [(t.id, t.status, t.origin) for t in st.tasks] == [
        ("T-01", "DONE", "initial"), ("T-02", "DONE", "initial"), ("T-03", "DONE", "initial"),
        ("T-04", "DONE", "cr-1")]
    assert "interrupted by cr-1" in " ".join(st.task("T-01").notes)
    cr = st.change_requests[0]
    assert cr.absorbed and cr.task_ids == ["T-04"] and cr.channel == "http"
    assert remote_log(h.bare)[0] == "feat(T-04): Add modulo"
    assert git(h.bare, "rev-parse", "main") == git(h.work, "rev-parse", "HEAD")
    # The delta plan saw the CR and its tokens; the CR task's build prompt carries the CR.
    calls = h.calls()
    plan_calls = [c for c, a in zip(calls, agents(h)) if a == "plan"]
    assert CR_TEXT in prompt_of(plan_calls[1]) and "`T-04`" in prompt_of(plan_calls[1])
    assert "Change request cr-1" in prompt_of(calls[-1])
    toks = json.loads((h.work / ".factory" / "CONTRACT_TOKENS.json").read_text(encoding="utf-8"))
    assert any(t["token"] == "modulo(a, b)" and t["source"] == "cr-1" for t in toks)
    assert "## cr-1" in (h.work / ".factory" / "ASSUMPTIONS.md").read_text(encoding="utf-8")


async def test_late_cr_waits_for_running_task_and_cancels_obsolete_work(harness):
    h = harness
    h.settings.CR_INTERRUPT_WINDOW_SEC = 0                           # every CR is "late"
    h.set_script([{"text": plan_json()},
                  build_step("multiply", sleep=3),
                  {"text": delta_json([modulo_task(deps=["T-02"])], cancel=["T-03"])},
                  build_step("multiply", "divide"),
                  modulo_step("multiply", "divide")])
    orch = make_orch(h)
    fired = {"done": False}

    def on(ev):
        if is_status(ev, "T-01", "RUNNING") and not fired["done"]:
            fired["done"] = True
            asyncio.get_running_loop().call_later(
                0.5, lambda: asyncio.ensure_future(orch.crs.submit(CR_TEXT, "http", True)))
    seen = hook_events(orch, on)
    await asyncio.wait_for(orch.run(FEATURE), 180)
    st = orch.store.load()
    assert st.error is None, st.error
    assert not any(e.type == "task_interrupted" for e in seen)
    assert any(e.type == "cr_waiting" for e in seen)
    assert {t.id: t.status for t in st.tasks} == {
        "T-01": "DONE", "T-02": "DONE", "T-03": "CANCELLED", "T-04": "DONE"}
    assert agents(h) == ["plan", "build", "plan", "build", "build"]
    # T-01 finished before the delta plan ran, and it is in the prompt as done.
    delta_prompt = prompt_of(h.calls()[2])
    assert '"id": "T-01"' in delta_prompt and '"status": "DONE"' in delta_prompt
    assert st.change_requests[0].absorbed
    assert remote_log(h.bare)[:3] == ["feat(T-04): Add modulo", "feat(T-02): Add divide",
                                      "feat(T-01): Add multiply"]


async def test_cr_during_listen_via_inbox_is_absorbed(harness):
    h = harness
    h.set_script([{"text": plan_json()}, build_step("multiply"),
                  build_step("multiply", "divide"), build_step("multiply", "divide", "power"),
                  {"text": delta_json([modulo_task()])},
                  modulo_step("multiply", "divide", "power")])
    orch = make_orch(h, listen=True)
    listens = {"n": 0}

    def on(ev):
        if ev.type == "stage_changed" and ev.data["stage"] == "LISTEN":
            listens["n"] += 1
            if listens["n"] == 1:
                drop_in_inbox(h.work / ".factory", CR_TEXT)
            elif listens["n"] == 2:
                orch.stop_listening()
    hook_events(orch, on)
    await asyncio.wait_for(orch.run(FEATURE), 180)
    st = orch.store.load()
    assert st.error is None, st.error
    assert st.stage == "LISTEN" and listens["n"] == 2
    assert [t.status for t in st.tasks] == ["DONE"] * 4
    cr = st.change_requests[0]
    assert cr.channel == "inbox" and cr.operator_relayed and cr.absorbed
    assert remote_log(h.bare)[0] == "feat(T-04): Add modulo"
    assert git(h.bare, "rev-parse", "main") == git(h.work, "rev-parse", "HEAD")
    assert list((h.work / ".factory" / "inbox" / "processed").glob("*.md"))


async def test_invalid_delta_plan_fails_cr_and_run_stays_green(harness):
    h = harness
    h.set_script([{"text": plan_json()}, build_step("multiply"),
                  {"text": "no idea"}, {"text": "still no idea"}, {"text": "nope"},
                  build_step("multiply", "divide"), build_step("multiply", "divide", "power")])
    orch = make_orch(h)
    fired = {"done": False}

    def on(ev):
        if is_status(ev, "T-01", "DONE") and not fired["done"]:
            fired["done"] = True
            asyncio.ensure_future(orch.crs.submit(CR_TEXT, "http", True))
    hook_events(orch, on)
    await asyncio.wait_for(orch.run(FEATURE), 180)
    st = orch.store.load()
    assert st.error is None, st.error
    assert [t.status for t in st.tasks] == ["DONE"] * 3
    assert st.change_requests[0].failed and not st.change_requests[0].absorbed
    assert "[AUTO-RESOLVED] The delta plan for change request cr-1" in \
        (h.work / ".factory" / "ASSUMPTIONS.md").read_text(encoding="utf-8")


async def test_failed_task_replanned_once_and_dependents_follow_replacement(harness):
    h = harness
    replacement = {"id": "T-04", "title": "Add multiply (replanned)",
                   "description": "Add `multiply(a, b)` correctly.", "depends_on": [],
                   "target_files": ["calc/ops.py", "tests/test_multiply.py"],
                   "contract_tokens": ["multiply"], "acceptance_ref": ["AC-1"],
                   "test_targets": ["tests/test_multiply.py"]}
    base = json.loads(plan_json().split("```json\n")[1].split("\n```")[0])
    replan = dict(base, tasks=[replacement], cancel_task_ids=["T-02"])
    h.set_script([{"text": plan_json(deps={"T-03": ["T-01"]})},
                  build_step("multiply", wrong="multiply"),
                  build_step("multiply", wrong="multiply"),
                  build_step("multiply", wrong="multiply"),
                  {"text": "```json\n" + json.dumps(replan) + "\n```"},
                  build_step("divide"),                               # T-02
                  build_step("multiply", "divide"),                   # T-04 (replacement)
                  build_step("multiply", "divide", "power")])         # T-03
    orch = make_orch(h)
    await asyncio.wait_for(orch.run(FEATURE), 240)
    st = orch.store.load()
    assert st.error is None, st.error
    status = {t.id: t.status for t in st.tasks}
    assert status == {"T-01": "CANCELLED", "T-02": "DONE", "T-03": "DONE", "T-04": "DONE"}
    assert st.task("T-03").depends_on == ["T-04"]
    assert st.task("T-04").replanned and st.task("T-04").origin == "initial"
    assert "replaced by ['T-04']" in " ".join(st.task("T-01").notes)
    assert remote_log(h.bare)[:3] == ["feat(T-03): Add power",
                                      "feat(T-04): Add multiply (replanned)",
                                      "feat(T-02): Add divide"]


def test_tasks_in_a_stack_without_test_runner_may_omit_test_targets():
    from backend.core.planner import check_plan, untested_roots
    from backend.models import PlanOutput, StackInfo
    stacks = [StackInfo(root="backend", language="python", test_cmd=["pytest"]),
              StackInfo(root="frontend", language="node", test_cmd=None,
                        build_cmd=["npm", "run", "build"])]
    assert untested_roots(stacks) == ["frontend"]
    ui = _task("T-01", target_files=["frontend/src/pages/StatsPage.tsx",
                                     "frontend/src/styles.css"], test_targets=[])
    api = _task("T-02", target_files=["backend/app/routers/stats.py"], test_targets=[])
    mixed = _task("T-03", target_files=["frontend/src/App.tsx", "backend/app/main.py"],
                  test_targets=[])
    out = PlanOutput(feature_summary="s", scope_in=[], scope_out=[], acceptance=[],
                     contracts=["nothing"], tasks=[ui, api, mixed])
    errors = check_plan(out, [], stacks)
    assert "task T-01 has no test_targets" not in errors
    assert "task T-02 has no test_targets" in errors
    assert "task T-03 has no test_targets" in errors
    # without stack info the rule stays strict
    assert "task T-01 has no test_targets" in check_plan(out, [])
    # delta plans follow the same rule
    st = RunState(run_id="r", repo=".", feature="f", tasks=[_task("T-09")])
    ctx = DeltaContext(st, git_log="", factory_tests=[], original_tests=set(), stacks=stacks)
    dout = DeltaPlanOutput(feature_summary="s", scope_in=[], scope_out=[], acceptance=[],
                           contracts=["nothing"], tasks=[ui.model_copy(update={"id": "T-10"})])
    assert not any("test_targets" in e for e in check_delta(dout, [], ctx, 6))


def test_plan_prompt_mentions_untested_roots():
    from backend.core.prompting import render
    from backend.core.planner import plan_schema
    text = render("plan.md", feature="f", tokens=[], repo_map="m", standards_summary="",
                  standards_rules=[], untested_roots=["frontend"], schema=plan_schema())
    assert "no test runner: frontend" in text
    assert "no test runner" not in render(
        "plan.md", feature="f", tokens=[], repo_map="m", standards_summary="",
        standards_rules=[], untested_roots=[], schema=plan_schema())
