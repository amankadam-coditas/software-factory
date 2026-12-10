from __future__ import annotations

import pytest

from backend.core.git_manager import GitError, GitManager, PushFailed, is_test_path
from backend.models import Event
from tests.conftest import git, make_fixture_repo

FILES = {
    "app/main.py": "def main():\n    return 1\n",
    "tests/test_x.py": "def test_x():\n    assert True\n",
    "src/foo.test.ts": "test('a', () => {})\n",
    "__tests__/a.js": "test('b', () => {})\n",
    "README.md": "hi\n",
}


@pytest.fixture
def repo(tmp_path):
    return make_fixture_repo(tmp_path, files=FILES)


async def test_setup_excludes_factory_and_snapshots_tests(repo):
    work, _ = repo
    events: list[Event] = []
    gm = GitManager(work, "origin", "main", emit=events.append)
    base = await gm.setup()
    assert base == git(work, "rev-parse", "HEAD")
    assert ".factory/" in (work / ".git" / "info" / "exclude").read_text().splitlines()
    assert not (work / ".gitignore").exists()  # never touch the repo's .gitignore
    (work / ".factory" / "junk.txt").write_text("x")
    assert git(work, "status", "--porcelain") == ""
    for p in ("tests/test_x.py", "src/foo.test.ts", "__tests__/a.js"):
        assert gm.is_original_test(p), p
    assert not gm.is_original_test("app/main.py")
    assert any(e.type == "git_setup" for e in events)


async def test_setup_switches_to_target_branch(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files=FILES)
    git(work, "checkout", "-b", "other")
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    assert git(work, "rev-parse", "--abbrev-ref", "HEAD") == "main"


async def test_commit_then_push_lands_on_remote(repo):
    work, bare = repo
    events: list[Event] = []
    gm = GitManager(work, "origin", "main", emit=events.append)
    base = await gm.setup()
    (work / "app" / "new.py").write_text("X = 1\n")
    assert await gm.changed_files(base) == ["app/new.py"]
    assert "+X = 1" in await gm.diff(base)
    sha = await gm.commit("feat(factory): [T-01] add new")
    await gm.push()
    assert git(bare, "rev-parse", "main") == sha
    assert await gm.remote_head() == sha
    author = git(work, "log", "-1", "--format=%an <%ae>")
    assert author == "ForgeLine <forgeline@localhost>"
    types = [e.type for e in events]
    assert "commit" in types and "push" in types


async def test_commit_with_nothing_raises(repo):
    work, _ = repo
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    with pytest.raises(GitError):
        await gm.commit("empty")


async def test_reset_hard_removes_untracked_but_keeps_factory(repo):
    work, _ = repo
    gm = GitManager(work, "origin", "main")
    base = await gm.setup()
    (work / ".factory" / "state.json").write_text("{}")
    (work / "stray.py").write_text("y = 2\n")
    (work / "app" / "main.py").write_text("broken\n")
    await gm.reset_hard(base)
    assert not (work / "stray.py").exists()
    assert (work / "app" / "main.py").read_text() == "def main():\n    return 1\n"
    assert (work / ".factory" / "state.json").exists()


async def test_push_failure_raises_after_retries(repo, monkeypatch):
    work, _ = repo
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    git(work, "remote", "set-url", "origin", str(work.parent / "missing.git"))
    (work / "z.py").write_text("z = 1\n")
    await gm.commit("feat(factory): z")
    with pytest.raises(PushFailed):
        await gm.push()


async def test_setup_fails_without_push_access(repo):
    work, _ = repo
    git(work, "remote", "set-url", "origin", str(work.parent / "missing.git"))
    with pytest.raises(PushFailed):
        await GitManager(work, "origin", "main").setup()


async def test_factory_test_registry_persists(repo):
    work, _ = repo
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    gm.register_factory_test("tests/test_forgeline_new.py")
    with pytest.raises(ValueError):
        gm.register_factory_test("tests/test_x.py")
    again = GitManager(work, "origin", "main")
    assert again.is_factory_test("tests/test_forgeline_new.py")
    assert again.is_original_test("tests/test_x.py")


@pytest.mark.parametrize("path,expected", [
    ("tests/test_x.py", True), ("pkg/foo_test.py", True), ("conftest.py", True),
    ("src/foo.test.ts", True), ("src/Foo.spec.tsx", True), ("__tests__/a.js", True),
    ("tests/fixtures/data.json", True), ("src/app.py", False), ("src/testing_utils.ts", False),
    ("docs/tests.md", False),
])
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected
