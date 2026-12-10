"""Project registry: the repos the control room can switch between.

A project is just a git repo path. Run state stays in each repo's own `.factory/` folder, so
this registry is a small JSON list (`projects.json`), not a database. With no file path it is
kept in memory only."""
from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class Project:
    id: str
    name: str
    path: str


def project_id(path: Path) -> str:
    return hashlib.sha1(str(path).lower().encode()).hexdigest()[:10]


def _git(repo: Path, *args: str) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def describe(p: Project, remote_name: str) -> dict:
    """Project plus live facts read from its repo: remote URL, branch, last run stage."""
    repo = Path(p.path)
    info = {**asdict(p), "exists": (repo / ".git").exists(), "remote": "", "branch": "", "last_stage": None}
    if not info["exists"]:
        return info
    info["remote"] = _git(repo, "remote", "get-url", remote_name)
    info["branch"] = _git(repo, "branch", "--show-current")
    try:
        info["last_stage"] = json.loads((repo / ".factory" / "state.json").read_text(encoding="utf-8")).get("stage")
    except (OSError, ValueError):
        pass
    return info


class ProjectRegistry:
    def __init__(self, file: Path | None = None) -> None:
        self.file = Path(file) if file else None
        self._items: dict[str, Project] = {}
        if self.file and self.file.exists():
            try:
                for d in json.loads(self.file.read_text(encoding="utf-8")):
                    self._items[d["id"]] = Project(**d)
            except (OSError, ValueError, TypeError, KeyError):
                self._items = {}

    def _save(self) -> None:
        if self.file:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            self.file.write_text(json.dumps([asdict(p) for p in self._items.values()], indent=2), encoding="utf-8")

    def list(self) -> list[Project]:
        return list(self._items.values())

    def get(self, pid: str) -> Project | None:
        return self._items.get(pid)

    def add(self, path: Path) -> Project:
        path = Path(path).resolve()
        p = self._items.get(project_id(path)) or Project(project_id(path), path.name, str(path))
        self._items[p.id] = p
        self._save()
        return p

    def remove(self, pid: str) -> bool:
        gone = self._items.pop(pid, None) is not None
        if gone:
            self._save()
        return gone


# ---- folder browsing + cloning (the server is localhost-only) ------------------------------------
import os
import re
import string
import sys

_URL_OK = re.compile(r"^(https?://|ssh://|git://|file://|[\w.-]+@[\w.-]+:)", re.I)
_MAX_ENTRIES = 500


def list_dir(path: str | None) -> dict:
    """Sub-folders of `path` (home when empty). On Windows an empty path with ?roots lists drives."""
    if path == "":
        if sys.platform == "win32":
            drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
            return {"path": "", "parent": None, "is_git": False,
                    "entries": [{"name": d, "path": d, "is_git": False} for d in drives]}
        path = "/"
    p = Path(path).expanduser() if path else Path.home()
    p = p.resolve()
    if not p.is_dir():
        raise NotADirectoryError(str(p))
    entries = []
    try:
        for child in sorted(p.iterdir(), key=lambda c: c.name.lower()):
            if child.name.startswith(".") or not child.is_dir():
                continue
            entries.append({"name": child.name, "path": str(child), "is_git": (child / ".git").exists()})
            if len(entries) >= _MAX_ENTRIES:
                break
    except PermissionError:
        pass
    parent = str(p.parent) if p.parent != p else ("" if sys.platform == "win32" else None)
    return {"path": str(p), "parent": parent, "is_git": (p / ".git").exists(), "entries": entries}


def repo_name_from_url(url: str) -> str:
    tail = re.split(r"[/:\\]", url.strip().rstrip("/"))[-1]
    name = re.sub(r"\.git$", "", tail)
    return re.sub(r"[^\w.-]", "-", name) or "repo"


def valid_clone_url(url: str) -> bool:
    return bool(_URL_OK.match(url.strip())) and not url.strip().startswith("-")
