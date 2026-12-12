"""The run trail on main: factory-logs/ with logs, prompts and agent output, a generated
FACTORY.md, a README docs task, and trail paths kept out of the factory's own diffs."""
from __future__ import annotations

from pathlib import Path

from backend.core import planner, run_report
from backend.core.git_manager import GitManager
from backend.models import RunState, StackInfo, Task
from tests.conftest import git, make_fixture_repo, make_settings
from tests.test_m4_loop import FEATURE, build_step, harness, plan_json, remote_log  # noqa: F401

TRAIL = dict(TRAIL_DIR="factory-logs", TRAIL_DOC="FACTORY.md", README_TASK=True)


def make_task(tid: str, files: list[str], tests: list[str] | None = None) -> Task:
    return Task(id=tid, title=f"task {tid}", description="d", target_files=files,
                test_targets=tests or [])


# ---- README task ---------------------------------------------------------------------------
def test_readme_task_is_added_last_once(tmp_path):
    (tmp_path / "Readme.md").write_text("# app\n", encoding="utf-8")
    tasks = [make_task("T-01", ["api/stats.ts"], ["api/stats.test.ts"]),
             make_task("T-02", ["web/Stats.tsx"])]
    out = planner.with_readme_task(tasks, tmp_path, "Adds a stats page")
    doc = out[-1]
    assert doc.id == "T-03" and doc.target_files == ["Readme.md"] and doc.test_targets == []
    assert doc.depends_on == ["T-01", "T-02"] and "stats page" in doc.description
    assert planner.with_readme_task(out, tmp_path, "x") == out


def test_docs_only_task_needs_no_test_targets():
    stacks = [StackInfo(root=".", language="node", test_cmd=["vitest", "run"])]
    assert not planner.needs_test_targets(make_task("T-09", ["README.md"]), stacks)
    assert planner.needs_test_targets(make_task("T-01", ["README.md", "src/a.ts"]), stacks)


# ---- trail files ---------------------------------------------------------------------------
def make_factory(tmp_path: Path) -> Path:
    f = tmp_path / ".factory"
    (f / "prompts").mkdir(parents=True)
    (f / "agent-logs").mkdir()
    (f / "prompts" / "T-01-BUILD-1.md").write_text("build it with key sk-secret-123",
                                                   encoding="utf-8")
    (f / "agent-logs" / "T-01-BUILD-1.jsonl").write_text('{"type":"text"}\n', encoding="utf-8")
    (f / "events.jsonl").write_text('{"type":"stage_changed"}\n', encoding="utf-8")
    (f / "ASSUMPTIONS.md").write_text("# Assumptions\n- Stats count only active cards.\n",
                                      encoding="utf-8")
    return f


def make_run_state(tmp_path) -> RunState:
    t = make_task("T-01", ["a.ts"])
    t.status, t.retries, t.notes = "DONE", 1, ["typecheck failed: TS2304"]
    return RunState(run_id="r1", repo=str(tmp_path), feature="Add stats", tasks=[t],
                    base_commit_sha="abc1234567", tests_baseline_passed=50,
                    tests_current_passed=55, human_interventions=1,
                    human_inputs=[{"at": "t", "kind": "restart", "summary": "resumed"}])


def test_trail_files_hold_logs_prompts_and_factory_md(tmp_path):
    f = make_factory(tmp_path)
    s = make_settings(UPSTREAM_API_KEY="sk-secret-123", **TRAIL)
    files = run_report.trail_files(make_run_state(tmp_path), f, s)
    for rel in ("FACTORY.md", "factory-logs/RUN_REPORT.md", "factory-logs/events.jsonl",
                "factory-logs/prompts/T-01-BUILD-1.md",
                "factory-logs/agent-logs/T-01-BUILD-1.jsonl"):
        assert rel in files, rel
    assert b"sk-secret-123" not in b"".join(files.values())
    doc = files["FACTORY.md"].decode()
    for heading in ("## How the factory works", "## How it tested its own work",
                    "## Decisions it made, and why", "## Where it got stuck, and what people did"):
        assert heading in doc
    assert "Stats count only active cards." in doc
    assert "T-01 needed 1 fix round(s): typecheck failed: TS2304" in doc
    assert "restart: resumed" in doc and "Baseline before any change: 50" in doc
    assert "coditas" not in doc.lower()


def test_trail_is_bounded_and_says_what_it_left_out(tmp_path):
    f = make_factory(tmp_path)
    (f / "agent-logs" / "T-00-PLAN-0.jsonl").write_text("x" * 5000, encoding="utf-8")
    s = make_settings(TRAIL_MAX_BYTES=3000, TRAIL_FILE_MAX_BYTES=4000, **TRAIL)
    files = run_report.trail_files(make_run_state(tmp_path), f, s)
    assert "factory-logs/agent-logs/T-00-PLAN-0.jsonl" not in files
    assert b"T-00-PLAN-0.jsonl" in files["factory-logs/LEFT_OUT.txt"]


def test_trail_disabled_by_empty_dir(tmp_path):
    f = make_factory(tmp_path)
    assert run_report.trail_files(make_run_state(tmp_path), f, make_settings()) == {}


# ---- git: trail paths are not the factory's work -------------------------------------------
async def test_trail_paths_stay_out_of_diffs_and_commit_past_gitignore(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={"app.py": "x = 1\n",
                                                 ".gitignore": "*.jsonl\n"})
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    gm.trail_paths = ("factory-logs", "FACTORY.md")
    base = await gm.head()
    (work / "factory-logs").mkdir()
    (work / "factory-logs" / "events.jsonl").write_text("{}\n", encoding="utf-8")
    (work / "FACTORY.md").write_text("# f\n", encoding="utf-8")
    (work / "app.py").write_text("x = 2\n", encoding="utf-8")
    assert await gm.changed_files(base) == ["app.py"]
    diff = await gm.diff(base)
    assert "app.py" in diff and "FACTORY.md" not in diff
    await gm.commit("chore(factory): run trail", paths=list(gm.trail_paths), force=True)
    tracked = git(work, "ls-files").splitlines()
    assert "factory-logs/events.jsonl" in tracked and "FACTORY.md" in tracked
    assert "app.py" in git(work, "status", "--porcelain")          # code left alone
    assert await gm.changed_files(await gm.head()) == ["app.py"]


# ---- end to end ----------------------------------------------------------------------------
async def test_run_commits_readme_and_trail_to_main(harness):
    h = harness
    for k, v in TRAIL.items():
        setattr(h.settings, k, v)
    readme = {"writes": {"README.md": "# calc\n\n## multiply, divide, power\n"},
              "text": "Documented."}
    h.set_script([{"text": plan_json()}, build_step("multiply"),
                  build_step("multiply", "divide"), build_step("multiply", "divide", "power"),
                  readme])
    orch = h.orchestrator()
    await orch.run(FEATURE)
    st = orch.store.load()
    assert st.error is None, st.error
    assert [t.status for t in st.tasks] == ["DONE"] * 4
    log = remote_log(h.bare)
    assert log[:3] == ["chore(factory): run trail, run end",
                       "chore(factory): run trail, feature shipped",
                       "feat(T-04): Document the feature in the README"]
    tree = git(h.bare, "ls-tree", "-r", "--name-only", "main").splitlines()
    assert "FACTORY.md" in tree and "factory-logs/RUN_REPORT.md" in tree
    assert any(p.startswith("factory-logs/prompts/") for p in tree)
    assert any(p.startswith("factory-logs/agent-logs/") for p in tree)
    author = git(h.bare, "log", "-1", "--format=%an", "main")
    assert author == "ForgeLine"
    assert st.last_pushed_sha == git(h.work, "rev-parse", "HEAD")
    assert git(h.work, "status", "--porcelain") == ""
