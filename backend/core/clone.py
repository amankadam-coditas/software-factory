"""Clone the target repository (private ones included) before a run.

`gh repo clone` is used when the GitHub CLI is installed, so its sign-in or GH_TOKEN covers
private repos; otherwise plain `git clone` with whatever credentials git has. An existing
checkout is left as it is."""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path


def clone_command(url: str, dest: Path, gh: str | None) -> list[str]:
    github = "github.com" in url or (url.count("/") == 1 and "://" not in url)
    if gh and github:
        return [gh, "repo", "clone", url, str(dest)]
    git = shutil.which("git") or "git"
    return [git, "clone", url, str(dest)]


async def clone_repo(url: str, dest: Path, timeout_s: int) -> tuple[bool, str]:
    """(ok, message). Never prints or returns credentials embedded in the URL."""
    dest = Path(dest)
    if (dest / ".git").exists():
        return True, f"{dest} is already a checkout; not cloning"
    if dest.exists() and any(dest.iterdir()):
        return False, f"{dest} exists and is not empty"
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = clone_command(url, dest, shutil.which("gh"))
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return False, f"clone timed out after {timeout_s}s"
    if proc.returncode != 0 or not (dest / ".git").exists():
        text = out.decode("utf-8", "replace").strip().splitlines()
        return False, "clone failed: " + (text[-1][:300] if text else f"exit {proc.returncode}")
    return True, f"cloned into {dest} with {Path(cmd[0]).stem}"
