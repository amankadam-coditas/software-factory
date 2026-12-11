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


# ---- trail: trailers, path-limited commits, report branch ----------------------------------
async def test_commit_carries_trailers_and_task_id(repo):
    work, _ = repo
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    gm.trailer_source = lambda: {"Factory-Run": "r1", "Factory-Tests": "3/3 passing"}
    (work / "app" / "main.py").write_text("def main():\n    return 2\n", encoding="utf-8")
    await gm.commit("feat(T-02): change main", trailers={"Factory-Model": "m-a"})
    body = git(work, "log", "-1", "--format=%B")
    assert body.splitlines()[0] == "feat(T-02): change main"
    trailers = git(work, "log", "-1", "--format=%(trailers:only)").splitlines()
    assert trailers == ["Factory-Task: T-02", "Factory-Run: r1", "Factory-Tests: 3/3 passing",
                        "Factory-Model: m-a"]


async def test_commit_limited_to_paths_leaves_the_rest(repo):
    work, _ = repo
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    (work / "app" / "main.py").write_text("x = 1\n", encoding="utf-8")
    (work / "README.md").write_text("changed\n", encoding="utf-8")
    await gm.commit("fix(QA-FIX): only main", paths=["app/main.py"])
    assert git(work, "show", "--name-only", "--format=", "HEAD").split() == ["app/main.py"]
    assert git(work, "status", "--porcelain").strip() == "M README.md"


async def test_publish_report_pushes_a_branch_without_touching_the_work_tree(repo):
    work, bare = repo
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    (work / "app" / "main.py").write_text("uncommitted\n", encoding="utf-8")
    head = git(work, "rev-parse", "HEAD")
    sha = await gm.publish_report({"RUN_REPORT.md": b"# r1\n", "STATUS.md": b"s\n"},
                                  "forgeline-run-report", "report(r1): gate")
    assert sha and git(bare, "rev-parse", "refs/heads/forgeline-run-report") == sha
    assert git(bare, "ls-tree", "--name-only", sha).split() == ["RUN_REPORT.md", "STATUS.md"]
    # target branch, HEAD, index and working tree untouched
    assert git(work, "rev-parse", "HEAD") == head == git(bare, "rev-parse", "refs/heads/main")
    assert git(work, "status", "--porcelain").strip() == "M app/main.py"
    assert (work / "app" / "main.py").read_text(encoding="utf-8") == "uncommitted\n"
    # unchanged content is not committed again; new content continues the branch
    assert await gm.publish_report({"RUN_REPORT.md": b"# r1\n", "STATUS.md": b"s\n"},
                                   "forgeline-run-report", "again") is None
    sha2 = await gm.publish_report({"RUN_REPORT.md": b"# r2\n"}, "forgeline-run-report", "end")
    assert git(bare, "rev-parse", f"{sha2}^") == sha
    with pytest.raises(GitError):
        await gm.publish_report({"a": b"x"}, "main", "never")


def test_report_files_scrub_secrets_and_proxy_keys(tmp_path):
    from backend.core.run_report import export_bundle, report_files
    from backend.models import RunState
    from tests.conftest import make_settings
    s = make_settings(UPSTREAM_API_KEY="nvapi-SECRET123456", REPORT_MAX_BYTES=60)
    f = tmp_path / ".factory"
    (f / "venv").mkdir(parents=True)
    (f / "venv" / "big.bin").write_bytes(b"x" * 10)
    (f / "events.jsonl").write_text("".join(f'{{"n": {i}, "k": "nvapi-SECRET123456"}}\n'
                                            for i in range(20)), encoding="utf-8")
    (f / "ledger.jsonl").write_text('{"key": "fl-T-01-abcdef1234"}\n', encoding="utf-8")
    st = RunState(run_id="r1", repo=str(tmp_path), feature="Add `x`",
                  human_inputs=[{"at": "t", "kind": "restart", "summary": "resumed"}])
    files = report_files(st, f, s, status="# status")
    joined = b"".join(files.values())
    assert b"SECRET" not in joined and b"abcdef1234" not in joined
    assert len(files["events.jsonl"]) <= 60 and files["events.jsonl"].startswith(b'{"n"')
    report = files["RUN_REPORT.md"].decode()
    assert "# ForgeLine run `r1`" in report and "**restart**: resumed" in report
    import io, zipfile
    names = zipfile.ZipFile(io.BytesIO(export_bundle(f, s))).namelist()
    assert "events.jsonl" in names and not any(n.startswith("venv/") for n in names)
