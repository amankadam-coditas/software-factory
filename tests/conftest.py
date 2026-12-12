from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import Settings  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures"


def make_settings(**overrides) -> Settings:
    base = dict(
        UPSTREAM_BASE_URL="https://upstream.test/v1",
        UPSTREAM_API_KEY="sk-test",
        MODEL_CODING_PRIMARY="model-a",
        MODEL_CODING_FALLBACKS="model-b",
        MODEL_FAST="model-fast",
        UPSTREAM_RPM=0,
        MAX_RETRIES_BEFORE_FALLBACK=2,
        # Older tests script exact commit logs; the trail and README task have their own.
        TRAIL_DIR="",
        README_TASK=False,
        GITHUB_ISSUES=False,
        BROWSER_CHECK=False,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def make_fixture_repo(tmp: Path, fixture: str | None = None, branch: str = "main",
                      files: dict[str, str] | None = None) -> tuple[Path, Path]:
    """Copy a fixture (or write `files`) into tmp/work, init git, add a bare remote,
    commit and push. Returns (work, bare)."""
    work = tmp / "work"
    bare = tmp / "remote.git"
    if fixture:
        shutil.copytree(FIXTURES / fixture, work,
                        ignore=shutil.ignore_patterns("node_modules", "__pycache__", ".factory"))
    else:
        work.mkdir(parents=True)
    for rel, content in (files or {}).items():
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    subprocess.run(["git", "init", "--bare", "-b", branch, str(bare)], check=True,
                   capture_output=True)
    _git(work, "init", "-b", branch)
    _git(work, "config", "user.name", "Fixture")
    _git(work, "config", "user.email", "fixture@localhost")
    _git(work, "config", "core.autocrlf", "false")
    _git(work, "add", "-A")
    _git(work, "commit", "-m", "initial")
    _git(work, "remote", "add", "origin", bare.as_posix())
    _git(work, "push", "-u", "origin", branch)
    return work, bare


def git(cwd: Path, *args: str) -> str:
    return _git(cwd, *args)
