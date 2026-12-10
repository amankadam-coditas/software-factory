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
import re
import sys

_URL_OK = re.compile(r"^(https?://|ssh://|git://|file://|[\w.-]+@[\w.-]+:)", re.I)


def validate_repo(path: str) -> dict:
    """Is `path` a git repository this server can use? Returns {valid, reason, path}.

    Denial cases get a specific reason: missing, not a folder, no read access, not a repo, or a
    sub-folder of a repo (with the repo root named so the user can pick that instead)."""
    raw = path.strip().strip('"')
    out = {"valid": False, "reason": "", "path": raw}
    if not raw:
        out["reason"] = "No folder selected."
        return out
    p = Path(raw).expanduser()
    if not p.exists():
        out["reason"] = f"{p} does not exist."
        return out
    if not p.is_dir():
        out["reason"] = f"{p} is not a folder."
        return out
    out["path"] = str(p.resolve())
    try:
        next(iter(p.iterdir()), None)
    except PermissionError:
        out["reason"] = "Access denied: this folder can't be read. Check its permissions or pick another."
        return out
    if (p / ".git").exists():
        # git refuses repos owned by another user ("dubious ownership"); surface that early
        r = subprocess.run(["git", "-C", str(p), "rev-parse", "--is-inside-work-tree"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            out["reason"] = "Git can't use this repository: " + (r.stderr.strip().splitlines() or ["unknown error"])[0]
            return out
        out["valid"] = True
        return out
    top = _git(p, "rev-parse", "--show-toplevel")
    out["reason"] = (f"This folder is inside the repository at {Path(top)}. Select that folder instead."
                     if top else "This folder is not a git repository (no .git folder).")
    return out


def pick_folder(title: str) -> str | None:
    """Open the operating system's own folder dialog on the machine running the server (the
    server is localhost-only) and return the chosen path, or None if the user cancelled."""
    if sys.platform == "win32":
        script = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$f=New-Object System.Windows.Forms.Form;$f.TopMost=$true;$f.ShowInTaskbar=$false;"
            "$f.StartPosition='CenterScreen';$f.Size=New-Object System.Drawing.Size(0,0);$f.Show();$f.Activate();"
            "$d=New-Object System.Windows.Forms.FolderBrowserDialog;"
            f"$d.Description='{title}';$d.ShowNewFolderButton=$true;"
            "if($d.ShowDialog($f) -eq 'OK'){[Console]::Out.Write($d.SelectedPath)};$f.Close()")
        cmd = ["powershell", "-NoProfile", "-STA", "-WindowStyle", "Hidden", "-Command", script]
    elif sys.platform == "darwin":
        cmd = ["osascript", "-e", f'POSIX path of (choose folder with prompt "{title}")']
    else:
        cmd = ["zenity", "--file-selection", "--directory", f"--title={title}"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except FileNotFoundError:
        raise RuntimeError("no native folder dialog is available on this system; paste the path instead")
    except subprocess.TimeoutExpired:
        return None
    out = r.stdout.strip()
    if sys.platform == "darwin":
        out = out.rstrip("/") or out
    return out or None


def repo_name_from_url(url: str) -> str:
    tail = re.split(r"[/:\\]", url.strip().rstrip("/"))[-1]
    name = re.sub(r"\.git$", "", tail)
    return re.sub(r"[^\w.-]", "-", name) or "repo"


def valid_clone_url(url: str) -> bool:
    return bool(_URL_OK.match(url.strip())) and not url.strip().startswith("-")
