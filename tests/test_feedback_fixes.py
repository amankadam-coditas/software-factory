"""Fixes from the JWT_Assignment run feedback: shared notes, tracked .pyc, agent failure reasons."""
from __future__ import annotations

from backend.core.git_manager import GitManager, is_junk
from backend.core.opencode_runner import AgentResult
from backend.core.planner import normalize
from backend.models import PlanOutput, Task
from tests.conftest import git, make_fixture_repo


def make_task(i: str) -> Task:
    return Task(id=i, title=i, description=i, target_files=["a.py"], test_targets=["t.py"])


def test_normalize_gives_each_task_its_own_notes():
    out = PlanOutput.model_construct(tasks=[make_task("T-01"), make_task("T-02")])
    normalize(out)
    out.tasks[0].notes.append("only T-01")
    assert out.tasks[1].notes == []


def test_is_junk():
    assert is_junk("src/pkg/__pycache__/m.cpython-313.pyc")
    assert is_junk("x.pyc")
    assert not is_junk("src/pkg/m.py")


async def test_tracked_pyc_is_ignored_and_never_committed(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={"a.py": "x = 1\n", "__pycache__/a.pyc": "old"})
    gm = GitManager(work, "origin", "main")
    base = await gm.setup()
    (work / "__pycache__" / "a.pyc").write_text("regenerated")
    (work / "a.py").write_text("x = 2\n")
    assert await gm.changed_files(base) == ["a.py"]
    await gm.commit("feat: change")
    assert git(work, "show", "HEAD:__pycache__/a.pyc") == "old"


def test_failure_reason_reports_why():
    base = dict(session_id=None, final_text="")
    assert AgentResult(0, False, False, **base).failure_reason == ""
    assert AgentResult(0, True, False, **base).failure_reason == "timed out"
    r = AgentResult(1, False, False, events=[{"type": "error", "error": "boom"}], **base)
    assert "code 1" in r.failure_reason and "boom" in r.failure_reason
    assert "no error output" in AgentResult(1, False, False, **base).failure_reason


async def test_preflight_flags_tracked_pyc_and_missing_httpx(tmp_path):
    from backend import preflight

    work, _ = make_fixture_repo(tmp_path, files={"a.py": "x=1\n", "pkg/__pycache__/a.pyc": "b",
                                                 "requirements.txt": "fastapi\n"})
    hygiene = await preflight.check_repo_hygiene(work)
    assert hygiene.ok and "WARN" in hygiene.detail and "a.pyc" in hygiene.detail
    deps = preflight.check_test_deps(work)
    assert deps.ok and "httpx" in deps.detail and "WARN" in deps.detail
    (work / "requirements.txt").write_text("fastapi\nhttpx\n")
    assert "WARN" not in preflight.check_test_deps(work).detail
