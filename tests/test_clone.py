"""run --clone: the factory clones the target repo itself (gh for GitHub, git otherwise)."""
from pathlib import Path

from backend.core.clone import clone_command, clone_repo
from tests.conftest import git, make_fixture_repo


def test_github_urls_use_gh_when_installed(tmp_path):
    dest = tmp_path / "app"
    assert clone_command("https://github.com/o/app.git", dest, "gh")[:3] == ["gh", "repo", "clone"]
    assert clone_command("o/app", dest, "gh")[:3] == ["gh", "repo", "clone"]
    assert clone_command("https://github.com/o/app.git", dest, None)[1] == "clone"
    assert clone_command("C:/x/origin.git", dest, "gh")[1] == "clone"


async def test_clones_a_local_remote_and_leaves_an_existing_checkout(tmp_path):
    _work, bare = make_fixture_repo(tmp_path, files={"a.py": "x = 1\n"})
    dest = tmp_path / "target"
    ok, msg = await clone_repo(str(bare), dest, 60)
    assert ok, msg
    assert (dest / "a.py").read_text(encoding="utf-8") == "x = 1\n"
    ok, msg = await clone_repo(str(bare), dest, 60)
    assert ok and "already a checkout" in msg


async def test_refuses_a_non_empty_folder_and_reports_failure(tmp_path):
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "f.txt").write_text("x", encoding="utf-8")
    ok, msg = await clone_repo(str(tmp_path / "nope.git"), busy, 30)
    assert not ok and "not empty" in msg
    ok, msg = await clone_repo(str(tmp_path / "nope.git"), tmp_path / "fresh", 30)
    assert not ok and msg.startswith("clone failed")


def test_workspace_members_are_installed_from_the_root(tmp_path):
    from backend.core.scout import workspace_root
    (tmp_path / "pnpm-workspace.yaml").write_text("packages:\n  - apps/*\n", encoding="utf-8")
    (tmp_path / "apps" / "api").mkdir(parents=True)
    assert workspace_root(tmp_path, tmp_path / "apps" / "api") == tmp_path.resolve()
    assert workspace_root(tmp_path, tmp_path) is None
    solo = tmp_path / "solo"
    (solo / "pkg").mkdir(parents=True)
    assert workspace_root(solo, solo / "pkg") is None
