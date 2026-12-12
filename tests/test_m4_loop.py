"""M4: planner, builder diff guard and orchestrator loop with a scripted fake agent."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from backend.core import opencode_runner
from backend.core.builder import diff_guard, ensure_junk_excluded
from backend.core.git_manager import GitManager
from backend.core.orchestrator import Orchestrator
from backend.core.planner import PlanError, plan
from backend.core.scout import detect_stacks, repo_files, resolve_commands, write_repo_map
from backend.core.test_results import merge_runs, run_tests
from backend.adapters.skills import CompiledStandards
from backend.models import ScoutResult, Task
from backend.proxy.llm_proxy import KeyRegistry
from backend.state_store import StateStore
from tests.conftest import git, make_fixture_repo, make_settings

FAKE = Path(__file__).resolve().parent / "fakes" / "fake_opencode.py"

OPS = '''"""Basic arithmetic operations."""


def add(a: float, b: float) -> float:
    """Return a + b."""
    return a + b


def subtract(a: float, b: float) -> float:
    """Return a - b."""
    return a - b
'''
FUNCS = {
    "multiply": "\n\ndef multiply(a: float, b: float) -> float:\n    return a * b\n",
    "divide": "\n\ndef divide(a: float, b: float) -> float:\n    return a / b\n",
    "power": "\n\ndef power(a: float, b: float) -> float:\n    return a ** b\n",
}
CASES = {"multiply": ("2, 3", "6"), "divide": ("6, 3", "2"), "power": ("2, 3", "8")}


def ops_with(*names: str) -> str:
    return OPS + "".join(FUNCS[n] for n in names)


def make_test(name: str, wrong: bool = False) -> str:
    args, want = CASES[name]
    want = "999" if wrong else want
    return (f"from calc.ops import {name}\n\n\ndef test_{name}():\n"
            f"    assert {name}({args}) == {want}\n")


def plan_json(deps: dict[str, list[str]] | None = None) -> str:
    deps = deps or {}
    tasks = []
    for i, name in enumerate(("multiply", "divide", "power"), 1):
        tid = f"T-0{i}"
        tasks.append({"id": tid, "title": f"Add {name}", "description": f"Add `{name}`.",
                      "depends_on": deps.get(tid, []), "target_files": ["calc/ops.py",
                      f"tests/test_{name}.py"], "contract_tokens": [name],
                      "acceptance_ref": [f"AC-{i}"], "test_targets": [f"tests/test_{name}.py"]})
    obj = {"feature_summary": "Add multiply, divide and power to calc.",
           "scope_in": ["three functions"], "scope_out": ["CLI"],
           "acceptance": [{"id": f"AC-{i}", "given": "two numbers", "when": f"{n} is called",
                           "then": "the result is right"}
                          for i, n in enumerate(("multiply", "divide", "power"), 1)],
           "contracts": ["`multiply(a, b)`, `divide(a, b)` and `power(a, b)` live in "
                         "calc/ops.py"],
           "standards_matrix": [], "tasks": tasks, "assumptions": ["floats are fine"]}
    return "I explored the repo. Here is the plan:\n```json\n" + json.dumps(obj) + "\n```"


FEATURE = ("Add `multiply(a, b)`, `divide(a, b)` and `power(a, b)` to calc/ops.py. "
           "Each must have tests. Keep the existing functions unchanged.")


def build_step(*names: str, wrong: str | None = None, sleep: float = 0) -> dict:
    writes = {"calc/ops.py": ops_with(*names)}
    for n in names:
        writes[f"tests/test_{n}.py"] = make_test(n, wrong=(n == wrong))
    step = {"writes": writes, "text": f"Added {names[-1]}."}
    if sleep:
        step["sleep"] = sleep
    return step


# ---- harness -------------------------------------------------------------------------
@pytest.fixture
def harness(tmp_path, monkeypatch):
    work, bare = make_fixture_repo(tmp_path, "py_app")
    script = tmp_path / "script.json"
    record = tmp_path / "record.jsonl"
    monkeypatch.setenv("FAKE_OC_MODE", "script")
    monkeypatch.setenv("FAKE_OC_SCRIPT", str(script))
    monkeypatch.setenv("FAKE_OC_RECORD", str(record))
    settings = make_settings(OPENCODE_BIN=f'"{sys.executable}" "{FAKE}"', TASK_TIMEOUT_SEC=60,
                             TARGET_BRANCH="main", AUTO_PUSH=True, MAX_FIX_RETRIES=2)
    runner = opencode_runner.AgentRunner(settings, KeyRegistry(), home=tmp_path / "oc",
                                         kill_grace_s=1)
    opencode_runner.configure(runner)

    async def no_qa(state, **_kw):    # M4/M5 tests script the build loop only; QA has its own tests
        from backend.models import QAReport
        return QAReport(skipped_reason="disabled in this test")
    async def no_gate(state, **_kw):
        from backend.models import GateReport
        return GateReport(pushed=True)
    from backend.core import gate, qa_agent
    monkeypatch.setattr(qa_agent, "run_qa", no_qa)
    monkeypatch.setattr(gate, "final_gate", no_gate)

    class H:
        pass
    h = H()
    h.work, h.bare, h.settings, h.script, h.record = work, bare, settings, script, record

    def set_script(steps):
        script.write_text(json.dumps(steps), encoding="utf-8")
    h.set_script = set_script

    def calls():
        if not record.exists():
            return []
        return [json.loads(x) for x in record.read_text(encoding="utf-8").splitlines() if x]
    h.calls = calls

    def orchestrator():
        git_ = GitManager(work, "origin", "main", emit=None)
        return Orchestrator(settings, StateStore(work / ".factory"), git_,
                            scout_fn=quick_scout, standards=CompiledStandards())
    h.orchestrator = orchestrator
    yield h
    opencode_runner.configure(None)


async def quick_scout(repo, git_, settings, emit):
    """Scout without installs: the project's own interpreter already has pytest, and
    `python -m pytest` from the repo root imports the fixture package."""
    files = await repo_files(repo)
    stacks = detect_stacks(repo, files)
    for st in stacks:
        st.python = sys.executable
        resolve_commands(repo, st)
    runs = {st.root: await run_tests(st, targets=None, timeout_s=120, repo=repo)
            for st in stacks if st.test_cmd}
    base = merge_runs(list(runs.values()))
    result = ScoutResult(stacks=stacks, install_ok=True, baseline=base, baseline_runs=runs,
                         known_failing=base.failed_ids, test_strategy="full")
    write_repo_map(repo, files, result, settings)
    (repo / ".factory" / "baseline.json").write_text(result.model_dump_json(), encoding="utf-8")
    return result


def prompt_of(call: dict) -> str:
    last = call["argv"][-1]
    if last.startswith("--file="):
        return Path(last[len("--file="):]).read_text(encoding="utf-8")
    return last


def remote_log(bare: Path) -> list[str]:
    return git(bare, "log", "--format=%s", "main").splitlines()


# ---- planner -----------------------------------------------------------------------
async def test_planner_valid_output_writes_artifacts(harness):
    h = harness
    h.set_script([{"text": plan_json()}])
    scout = await quick_scout(h.work, None, h.settings, None)
    p = await plan(FEATURE, scout, CompiledStandards(), h.settings, repo=h.work)
    assert [t.id for t in p.tasks] == ["T-01", "T-02", "T-03"]
    f = h.work / ".factory"
    for name in ("CONTRACT_TOKENS.json", "INCEPTION_SPEC.md", "TASKS.json", "ASSUMPTIONS.md"):
        assert (f / name).exists(), name
    toks = {t["token"] for t in json.loads((f / "CONTRACT_TOKENS.json").read_text())}
    assert {"multiply(a, b)", "divide(a, b)", "power(a, b)", "calc/ops.py"} <= toks
    spec = (f / "INCEPTION_SPEC.md").read_text(encoding="utf-8")
    assert "AC-1" in spec and "Given two numbers" in spec
    call = h.calls()[0]
    assert "--agent" in call["argv"] and call["argv"][call["argv"].index("--agent") + 1] == "plan"


async def test_planner_missing_token_is_rejected_and_repaired(harness):
    h = harness
    bad = plan_json().replace("`power(a, b)` live", "power live")
    h.set_script([{"text": bad}, {"text": plan_json()}])
    scout = await quick_scout(h.work, None, h.settings, None)
    p = await plan(FEATURE, scout, CompiledStandards(), h.settings, repo=h.work)
    assert any("power(a, b)" in c for c in p.spec.contracts)
    calls = h.calls()
    assert len(calls) == 2
    assert "--session" in calls[1]["argv"]          # repair runs in the same session
    assert "power(a, b)" in prompt_of(calls[1])     # and names the missing token


def plan_obj() -> dict:
    return json.loads(plan_json().split("```json\n")[1].split("\n```")[0])


async def test_planner_rejects_unfixable_plan_after_every_repair(harness):
    h = harness
    bad = plan_obj()
    bad["tasks"] = [dict(bad["tasks"][0], id=f"T-{i:02d}") for i in range(1, 9)]   # 8 > 6
    h.set_script([{"text": json.dumps(bad)}] * 3)
    scout = await quick_scout(h.work, None, h.settings, None)
    with pytest.raises(PlanError) as e:
        await plan(FEATURE, scout, CompiledStandards(), h.settings, repo=h.work)
    assert any("8 tasks" in x for x in e.value.errors)
    assert len(h.calls()) == 1 + h.settings.PLAN_REPAIR_ATTEMPTS


async def test_planner_auto_resolves_what_it_safely_can_after_repairs(harness):
    """The rehearsal failure: tasks that only edit manifests name no tests, a dependency
    points at a later task, and the plan has one task. After the repairs the factory
    accepts it: the task is verified by the full suite, and every fix is written down."""
    h = harness
    one = plan_obj()
    t = dict(one["tasks"][0], test_targets=[], depends_on=["T-09"],
             target_files=["pyproject.toml"])
    one["tasks"] = [t]
    events = []
    h.set_script([{"text": "Here is my plan, explained in prose only."},
                  {"text": json.dumps(one)}, {"text": json.dumps(one)}])
    scout = await quick_scout(h.work, None, h.settings, None)
    p = await plan(FEATURE, scout, CompiledStandards(), h.settings, repo=h.work,
                   emit=events.append)
    assert [x.id for x in p.tasks] == ["T-01"] and p.tasks[0].depends_on == []
    auto = "\n".join(p.spec.assumptions)
    assert "names no test files" in auto and "depended on ['T-09']" in auto
    rejected = [e.data["attempt"] for e in events if e.type == "plan_rejected"]
    assert rejected == [1, 2, 3]
    assert any(e.type == "plan_auto_resolved" for e in events)
    assert "[AUTO-RESOLVED]" in (h.work / ".factory" / "ASSUMPTIONS.md").read_text(encoding="utf-8")


# ---- diff guard ---------------------------------------------------------------------
@pytest.fixture
def guard_repo(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={
        "app.py": "x = 1\n", "lib.py": "y = 1\n", "tests/test_app.py": "def test_x(): pass\n",
        "uv.lock": "lock\n", "pyproject.toml": "[project]\nname='a'\n",
        ".github/workflows/ci.yml": "on: push\n", "a.py": "", "b.py": "", "c.py": ""})
    return work


async def _guard(work, edits, task_kw=None):
    g = GitManager(work, "origin", "main", auto_push=False)
    base = await g.setup()
    ensure_junk_excluded(work)
    for rel, content in edits.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(content, encoding="utf-8")
    kw = dict(id="T-01", title="t", description="d", target_files=["app.py"],
              test_targets=["tests/test_new.py"])
    kw.update(task_kw or {})
    v, _ = await diff_guard(Task(**kw), g, base, tolerance=2)
    return v


async def test_diff_guard_clean_change_passes(guard_repo):
    v = await _guard(guard_repo, {"app.py": "x = 2\n", "tests/test_new.py": "def test(): pass\n",
                                  "calc/__pycache__/m.cpython-313.pyc": "junk",
                                  ".pytest_cache/v/x": "junk"})
    assert v == []


async def test_diff_guard_no_change(guard_repo):
    assert await _guard(guard_repo, {}) == ["no files changed"]


async def test_diff_guard_original_test_changed(guard_repo):
    v = await _guard(guard_repo, {"app.py": "x = 2\n", "tests/test_app.py": "def test_x(): 1\n"})
    assert any("original test" in x for x in v)


async def test_diff_guard_lockfile_in_feature_task(guard_repo):
    v = await _guard(guard_repo, {"app.py": "x = 2\n", "uv.lock": "changed\n"})
    assert any("lockfile" in x for x in v)
    git(guard_repo, "checkout", "--", ".")
    v = await _guard(guard_repo, {"uv.lock": "changed again\n"}, {"kind": "dependency"})
    assert not any("lockfile" in x for x in v)


async def test_diff_guard_manifest_in_feature_task(guard_repo):
    v = await _guard(guard_repo, {"app.py": "x = 2\n", "pyproject.toml": "[project]\nname='b'\n"})
    assert any("manifest" in x for x in v)


async def test_diff_guard_outside_target_files(guard_repo):
    v = await _guard(guard_repo, {"app.py": "x = 2\n", "a.py": "1", "b.py": "1", "c.py": "1"})
    assert any("outside target_files" in x for x in v)
    git(guard_repo, "checkout", "--", ".")
    v = await _guard(guard_repo, {"a.py": "2", "b.py": "2"})
    assert not any("outside target_files" in x for x in v)


async def test_diff_guard_github_dir(guard_repo):
    v = await _guard(guard_repo, {"app.py": "x = 2\n", ".github/workflows/ci.yml": "on: pr\n"})
    assert any(".github/" in x for x in v)


# ---- orchestrator --------------------------------------------------------------------
async def test_three_task_run_pushes_three_commits(harness):
    h = harness
    h.set_script([{"text": plan_json()}, build_step("multiply"),
                  build_step("multiply", "divide"), build_step("multiply", "divide", "power")])
    orch = h.orchestrator()
    await orch.run(FEATURE)
    st = orch.store.load()
    assert st.error is None, st.error
    assert st.stage == "LISTEN" and st.finished
    assert [t.status for t in st.tasks] == ["DONE"] * 3
    assert all(t.pushed for t in st.tasks)
    log = remote_log(h.bare)
    assert log[:3] == ["feat(T-03): Add power", "feat(T-02): Add divide", "feat(T-01): Add multiply"]
    assert st.last_pushed_sha == git(h.work, "rev-parse", "HEAD")
    assert git(h.work, "status", "--porcelain") == ""
    factory_tests = json.loads((h.work / ".factory" / "factory_tests.json").read_text())
    assert "tests/test_power.py" in factory_tests
    builds = [c for c in h.calls() if c["argv"][c["argv"].index("--agent") + 1] == "build"]
    assert len(builds) == 3


async def test_failing_task_rolled_back_and_skipped_independent_ships(harness):
    h = harness
    h.set_script([{"text": plan_json(deps={"T-03": ["T-01"]})},
                  build_step("multiply", wrong="multiply"),      # T-01 build
                  build_step("multiply", wrong="multiply"),      # fix 1
                  build_step("multiply", wrong="multiply"),      # fix 2
                  {"text": "I cannot plan this."},               # replan
                  {"text": "Still no plan."},                    # replan repair
                  build_step("divide")])                         # T-02
    orch = h.orchestrator()
    await orch.run(FEATURE)
    st = orch.store.load()
    assert st.error is None, st.error
    status = {t.id: t.status for t in st.tasks}
    assert status == {"T-01": "SKIPPED", "T-02": "DONE", "T-03": "SKIPPED"}
    assert st.task("T-01").retries == 2 and st.task("T-01").replanned
    assert remote_log(h.bare)[0] == "feat(T-02): Add divide"
    assert len(remote_log(h.bare)) == 2
    ops = (h.work / "calc" / "ops.py").read_text(encoding="utf-8")
    assert "def divide" in ops and "def multiply" not in ops
    assert not (h.work / "tests" / "test_multiply.py").exists()
    fixes = [c for c in h.calls() if "--session" in c["argv"]
             and c["argv"][c["argv"].index("--agent") + 1] == "build"]
    assert len(fixes) == 2                                        # fixes reuse the session
    assert "previous attempt failed" in prompt_of(fixes[0])
    assert "test_multiply" in prompt_of(fixes[0])


async def test_crash_mid_task_resumes_from_state(harness):
    h = harness
    h.set_script([{"text": plan_json()}, build_step("multiply"),
                  build_step("multiply", "divide", sleep=60)])
    orch = h.orchestrator()
    run = asyncio.create_task(orch.run(FEATURE))
    state_path = h.work / ".factory" / "state.json"
    for _ in range(600):
        await asyncio.sleep(0.1)
        if state_path.exists():
            st = json.loads(state_path.read_text(encoding="utf-8"))
            t2 = next((t for t in st.get("tasks", []) if t["id"] == "T-02"), None)
            if t2 and t2["status"] == "RUNNING":
                break
    await asyncio.sleep(1.0)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    st = StateStore(h.work / ".factory").load()
    assert st.task("T-01").status == "DONE" and st.task("T-02").status == "RUNNING"
    # A half-written change the crash left behind must not survive the resume.
    (h.work / "calc" / "ops.py").write_text(ops_with("multiply") + "\nBROKEN = (\n",
                                            encoding="utf-8")

    h.set_script([build_step("multiply", "divide"), build_step("multiply", "divide", "power")])
    orch2 = h.orchestrator()
    await orch2.resume()
    st = orch2.store.load()
    assert st.error is None, st.error
    # the restart is a logged human input
    assert [h["kind"] for h in st.human_inputs] == ["restart"] and st.human_interventions == 1
    # the trail is in the fork: trailers on the commits and a pushed report branch
    trailers = git(h.bare, "log", "-1", "--format=%(trailers:only)", "main")
    assert "Factory-Task: T-03" in trailers and f"Factory-Run: {st.run_id}" in trailers
    report = git(h.bare, "show", "forgeline-run-report:RUN_REPORT.md")
    assert f"# ForgeLine run `{st.run_id}`" in report and "**restart**" in report
    assert [t.status for t in st.tasks] == ["DONE"] * 3
    assert remote_log(h.bare)[:3] == ["feat(T-03): Add power", "feat(T-02): Add divide",
                                      "feat(T-01): Add multiply"]
    assert "BROKEN" not in (h.work / "calc" / "ops.py").read_text(encoding="utf-8")
