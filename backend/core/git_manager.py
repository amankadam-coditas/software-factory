"""All Git operations on the target repo. The coding agent never commits; this does."""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path, PurePosixPath
from typing import Callable

from ..models import Event

_JUNK_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
              "node_modules", ".vite", ".vitest", "htmlcov", ".nyc_output"}
_JUNK_SUFFIXES = (".pyc", ".pyo")


def is_junk(path: str) -> bool:
    """Build and test by-products: never the agent's work, even when the repo tracks them."""
    parts = PurePosixPath(path.replace("\\", "/")).parts
    return path.endswith(_JUNK_SUFFIXES) or any(p in _JUNK_DIRS for p in parts)

AUTHOR_NAME = "ForgeLine"
AUTHOR_EMAIL = "forgeline@localhost"
PUSH_ATTEMPTS = 3

_TEST_DIRS = {"tests", "test", "__tests__", "spec", "specs", "e2e", "testing"}
_PY_TEST_FILE = re.compile(r"^(test_.*|.*_test|conftest)\.py$")
_JS_TEST_FILE = re.compile(r"^.*\.(test|spec)\.(js|jsx|ts|tsx|mjs|cjs|mts|cts)$")
_CODE_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts",
             ".snap", ".json", ".yaml", ".yml"}


class GitError(RuntimeError):
    pass


class PushFailed(GitError):
    pass


_JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")
_SETUP_FILE = re.compile(r"^(jest|vitest|vite)\.(setup|config)(\..*)?\.(js|ts|mjs|cjs|mts|cts)$|"
                         r"^setupTests\.(js|ts|jsx|tsx)$|^(pytest\.ini|conftest\.py)$")


def is_test_file(path: str) -> bool:
    """Strict: a file a test runner would collect (not fixtures or data under tests/)."""
    p = PurePosixPath(path.replace("\\", "/"))
    if _PY_TEST_FILE.match(p.name) and p.name != "conftest.py":
        return True
    if _JS_TEST_FILE.match(p.name):
        return True
    return "__tests__" in p.parts[:-1] and p.suffix in _JS_EXT


def is_protected_test_asset(path: str) -> bool:
    """Anything that shapes what an original test asserts: test files, every file under a
    test directory (fixtures, data, snapshots), jest snapshots and runner setup files."""
    p = PurePosixPath(path.replace("\\", "/"))
    if is_test_path(path) or "__snapshots__" in p.parts[:-1] or p.suffix == ".snap":
        return True
    if any(part in _TEST_DIRS for part in p.parts[:-1]):
        return True
    return bool(_SETUP_FILE.match(p.name))


def is_test_path(path: str) -> bool:
    """True if `path` looks like a test file for Python or JS/TS."""
    p = PurePosixPath(path.replace("\\", "/"))
    name = p.name
    if _PY_TEST_FILE.match(name) or _JS_TEST_FILE.match(name):
        return True
    in_test_dir = any(part in _TEST_DIRS for part in p.parts[:-1])
    return in_test_dir and p.suffix in _CODE_EXT


class GitManager:
    def __init__(self, repo: Path, remote: str, branch: str, *, auto_push: bool = True,
                 timeout_s: int = 120, emit: Callable[[Event], None] | None = None) -> None:
        self.repo = Path(repo).resolve()
        self.remote = remote
        self.branch = branch
        self.auto_push = auto_push
        self.timeout_s = timeout_s
        self._emit = emit
        self.factory_dir = self.repo / ".factory"
        self._orig_path = self.factory_dir / "original_tests.json"
        self._factory_path = self.factory_dir / "factory_tests.json"
        self._base_path = self.factory_dir / "base_commit"
        try:
            self.base_commit_sha: str | None = self._base_path.read_text(encoding="utf-8").strip() or None
        except OSError:
            self.base_commit_sha = None
        self._original: set[str] = self._load_set(self._orig_path)
        self._factory: set[str] = self._load_set(self._factory_path)

    # ---- plumbing ------------------------------------------------------------
    async def _git(self, *args: str, check: bool = True, timeout: int | None = None,
                   env: dict[str, str] | None = None) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=str(self.repo),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
            env={**os.environ, **env} if env else None)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout or self.timeout_s)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise GitError(f"git {' '.join(args)} timed out")
        except asyncio.CancelledError:
            # A cancelled run (lockdown, CR interruption, crash) must not leave git running
            # and holding .git/index.lock.
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            raise
        so = out.decode("utf-8", "replace")
        se = err.decode("utf-8", "replace")
        if check and proc.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed ({proc.returncode}): {se.strip() or so.strip()}")
        return proc.returncode, so, se

    def _event(self, type_: str, **data) -> None:
        if self._emit:
            self._emit(Event(type=type_, data=data))

    @staticmethod
    def _load_set(path: Path) -> set[str]:
        try:
            return set(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return set()

    @staticmethod
    def _save_set(path: Path, items: set[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sorted(items), indent=2), encoding="utf-8")

    # ---- setup ---------------------------------------------------------------
    async def setup(self) -> str:
        """Check out the target branch, exclude .factory/, verify push access and
        snapshot the original test files. Returns base_commit_sha."""
        self.factory_dir.mkdir(parents=True, exist_ok=True)
        self._exclude_factory_dir()
        current = (await self._git("rev-parse", "--abbrev-ref", "HEAD"))[1].strip()
        if current != self.branch:
            code, _, _ = await self._git("rev-parse", "--verify", "--quiet",
                                         f"refs/heads/{self.branch}", check=False)
            if code == 0:
                await self._git("checkout", self.branch)
            else:
                await self._git("fetch", self.remote, self.branch, check=False)
                code, _, _ = await self._git("rev-parse", "--verify", "--quiet",
                                             f"refs/remotes/{self.remote}/{self.branch}", check=False)
                if code == 0:
                    await self._git("checkout", "-b", self.branch, f"{self.remote}/{self.branch}")
                else:
                    await self._git("checkout", "-b", self.branch)
        if self.base_commit_sha is None or not self._orig_path.exists():
            self.base_commit_sha = await self.head()
        if self.auto_push:
            code, _, err = await self._git("push", "--dry-run", self.remote,
                                           f"HEAD:refs/heads/{self.branch}", check=False)
            if code != 0:
                raise PushFailed(f"push dry-run failed: {err.strip()}")
        if not self._orig_path.exists():
            files = (await self._git("ls-files", "-z"))[1].split("\0")
            self._original = {f for f in files if f and is_protected_test_asset(f)}
            self._save_set(self._orig_path, self._original)
            self._base_path.write_text(self.base_commit_sha, encoding="utf-8")
        self._event("git_setup", base_commit_sha=self.base_commit_sha, branch=self.branch,
                    original_tests=len(self._original))
        return self.base_commit_sha

    def _exclude_factory_dir(self) -> None:
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if ".factory/" not in text.splitlines():
            if text and not text.endswith("\n"):
                text += "\n"
            exclude.write_text(text + ".factory/\n", encoding="utf-8")

    # ---- queries -------------------------------------------------------------
    async def head(self) -> str:
        return (await self._git("rev-parse", "HEAD"))[1].strip()

    # The run trail the factory commits itself: never part of the work it reviews.
    trail_paths: tuple[str, ...] = ()

    def is_trail(self, path: str) -> bool:
        return any(path == t or path.startswith(t.rstrip("/") + "/") for t in self.trail_paths)

    def _trail_pathspec(self) -> list[str]:
        return ["--", ".", *(f":(exclude){t}" for t in self.trail_paths)] \
            if self.trail_paths else []

    async def _untracked(self) -> list[str]:
        out = (await self._git("ls-files", "--others", "--exclude-standard", "-z"))[1]
        return [f for f in out.split("\0")
                if f and not f.startswith(".factory/") and not self.is_trail(f)]

    async def changed_files(self, since: str) -> list[str]:
        """Files changed since `since`: committed, staged, unstaged and untracked."""
        # --no-renames: a renamed original test must show up under its old path too.
        out = (await self._git("diff", "--no-renames", "--name-only", "-z", since))[1]
        files = {f for f in out.split("\0") if f}
        files.update(await self._untracked())
        return sorted(f for f in files if not f.startswith(".factory/") and not is_junk(f)
                      and not self.is_trail(f))

    async def restore_tracked_junk(self) -> list[str]:
        """Undo changes to tracked build by-products (.pyc and friends) so they are never
        committed or counted by the diff guard. Returns the restored paths."""
        out = (await self._git("diff", "--no-renames", "--name-only", "-z", "HEAD"))[1]
        junk = [f for f in out.split("\0") if f and is_junk(f)]
        for i in range(0, len(junk), 50):
            await self._git("checkout", "HEAD", "--", *junk[i:i + 50])
        return junk

    async def diff(self, since: str) -> str:
        """Unified diff of the working tree against `since`, untracked files included."""
        text = (await self._git("diff", "--no-color", since, *self._trail_pathspec()))[1]
        parts = [text] if text else []
        for rel in await self._untracked():
            p = self.repo / rel
            try:
                body = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            lines = body.splitlines()
            hunk = [f"diff --git a/{rel} b/{rel}", "new file mode 100644", "--- /dev/null",
                    f"+++ b/{rel}", f"@@ -0,0 +1,{len(lines)} @@"]
            hunk += ["+" + ln for ln in lines]
            parts.append("\n".join(hunk) + "\n")
        return "".join(p if p.endswith("\n") else p + "\n" for p in parts)

    async def touched_original_tests(self) -> list[str]:
        """Original test assets that differ from base_commit_sha or no longer exist,
        whatever happened in between (edits, deletes, renames, mode changes)."""
        if not self._original or not self.base_commit_sha:
            return []
        out = (await self._git("diff", "--no-renames", "--name-only", "-z",
                               self.base_commit_sha, "--", ":/"))[1]
        changed = {f for f in out.split("\0") if f}
        touched = {f for f in changed if f in self._original}
        touched |= {f for f in self._original if not (self.repo / f).exists()}
        return sorted(touched)

    async def is_clean(self) -> bool:
        out = (await self._git("status", "--porcelain"))[1]
        return not out.strip()

    async def log_stat(self, since: str) -> str:
        return (await self._git("log", "--stat", "--no-color", f"{since}..HEAD"))[1]

    # ---- trailers ------------------------------------------------------------
    trailer_source: Callable[[], dict[str, str]] | None = None

    def _trailer_lines(self, message: str, trailers: dict[str, str] | None) -> list[str]:
        out: dict[str, str] = {}
        m = re.match(r"^[a-z]+\(([^)]+)\):", message)
        if m:
            out["Factory-Task"] = m.group(1)
        if self.trailer_source is not None:
            try:
                out.update(self.trailer_source() or {})
            except Exception:  # noqa: BLE001 - trailers are a report, never a reason to fail
                pass
        out.update(trailers or {})
        return [f"{k}: {' '.join(str(v).split())}" for k, v in out.items() if str(v).strip()]

    # ---- mutations -----------------------------------------------------------
    async def commit(self, message: str, *, paths: list[str] | None = None,
                     trailers: dict[str, str] | None = None, force: bool = False) -> str:
        """Commit everything (or only `paths`). Trailers from `trailer_source` (run-level:
        tests, tokens, cost, human inputs) and `trailers` are appended as a final paragraph,
        with `Factory-Task` taken from a `type(TASK): subject` message."""
        await self.restore_tracked_junk()
        if paths:
            # force: the trail goes in even where the repo's .gitignore matches its files
            await self._git("add", "-A", *(["-f"] if force else []), "--", *paths)
        else:
            await self._git("add", "-A")
        code, _, _ = await self._git("diff", "--cached", "--quiet", check=False)
        if code == 0:
            raise GitError("nothing to commit")
        lines = self._trailer_lines(message, trailers)
        extra = ["-m", "\n".join(lines)] if lines else []
        await self._git("-c", f"user.name={AUTHOR_NAME}", "-c", f"user.email={AUTHOR_EMAIL}",
                        "commit", "--no-verify", "-m", message, *extra)
        sha = await self.head()
        self._event("commit", sha=sha, message=message)
        return sha

    async def push(self) -> None:
        """Push HEAD to the target branch. 3 attempts, then PushFailed."""
        if not self.auto_push:
            return
        last = ""
        for attempt in range(1, PUSH_ATTEMPTS + 1):
            code, _, err = await self._git("push", self.remote, f"HEAD:refs/heads/{self.branch}",
                                           check=False)
            if code == 0:
                sha = await self.head()
                self._event("push", sha=sha, attempt=attempt)
                return
            last = err.strip()
            await asyncio.sleep(min(2 ** attempt, 8) * 0.25)
        self._event("error", where="push", message=last)
        raise PushFailed(last)

    async def publish_report(self, files: dict[str, bytes], branch: str, message: str) -> str | None:
        """Commit `files` as the whole tree of `branch`, on top of its previous tip, and push
        it. Plumbing only, through a private index: the working tree, the real index and the
        target branch are never touched. Returns the commit, or None when nothing changed."""
        if not branch or branch == self.branch:
            raise GitError("the report branch must differ from the target branch")
        ref = f"refs/heads/{branch}"
        index = self.factory_dir / "report.index"
        blobs = self.factory_dir / "report_blobs"
        index.unlink(missing_ok=True)
        blobs.mkdir(parents=True, exist_ok=True)
        env = {"GIT_INDEX_FILE": str(index)}
        ident = {"GIT_AUTHOR_NAME": AUTHOR_NAME, "GIT_AUTHOR_EMAIL": AUTHOR_EMAIL,
                 "GIT_COMMITTER_NAME": AUTHOR_NAME, "GIT_COMMITTER_EMAIL": AUTHOR_EMAIL}
        try:
            parent = None
            if self.auto_push:      # continue the remote branch so the push fast-forwards
                code, _, _ = await self._git("fetch", "--quiet", self.remote, f"+{ref}:{ref}",
                                             check=False)
            code, out, _ = await self._git("rev-parse", "--verify", "--quiet", ref, check=False)
            if code == 0 and out.strip():
                parent = out.strip()
            await self._git("read-tree", "--empty", env=env)
            for i, (name, data) in enumerate(sorted(files.items())):
                tmp = blobs / f"{i}.blob"
                tmp.write_bytes(data)
                sha = (await self._git("hash-object", "-w", str(tmp)))[1].strip()
                await self._git("update-index", "--add", "--cacheinfo",
                                f"100644,{sha},{name}", env=env)
            tree = (await self._git("write-tree", env=env))[1].strip()
            if parent is not None:
                ptree = (await self._git("rev-parse", f"{parent}^{{tree}}"))[1].strip()
                if ptree == tree:
                    return None
            args = ["commit-tree", tree, "-m", message] + (["-p", parent] if parent else [])
            commit = (await self._git(*args, env=ident))[1].strip()
            await self._git("update-ref", ref, commit)
            if self.auto_push:
                await self._git("push", "--quiet", self.remote, f"{commit}:{ref}")
            self._event("report_published", branch=branch, sha=commit, files=len(files),
                        pushed=self.auto_push)
            return commit
        finally:
            index.unlink(missing_ok=True)
            for f in blobs.glob("*.blob"):
                f.unlink(missing_ok=True)

    async def remote_head(self) -> str | None:
        code, out, _ = await self._git("ls-remote", self.remote, f"refs/heads/{self.branch}",
                                       check=False)
        if code != 0 or not out.strip():
            return None
        return out.split()[0]

    async def reset_hard(self, sha: str) -> None:
        """Reset to `sha` and remove untracked files. Ignored files (.factory/,
        node_modules, venvs) survive because clean runs without -x."""
        await self._git("reset", "--hard", sha)
        await self._git("clean", "-fd", "-e", ".factory/")
        self._event("reset", sha=sha)

    async def discard(self, paths: list[str]) -> None:
        """Undo changes to specific paths: tracked files are restored to HEAD, untracked
        ones are deleted."""
        for rel in paths:
            code, _, _ = await self._git("ls-files", "--error-unmatch", "--", rel, check=False)
            if code == 0:
                await self._git("checkout", "HEAD", "--", rel)
            else:
                try:
                    (self.repo / rel).unlink()
                except OSError:
                    pass

    def clear_stale_lock(self) -> None:
        """Remove .git/index.lock left by a git process killed mid-operation."""
        lock = self.repo / ".git" / "index.lock"
        try:
            lock.unlink()
            self._event("git_lock_cleared")
        except FileNotFoundError:
            pass
        except OSError:
            pass

    # ---- test-file registries -----------------------------------------------
    def is_original_test(self, path: str) -> bool:
        return path.replace("\\", "/") in self._original

    def register_factory_test(self, path: str) -> None:
        path = path.replace("\\", "/")
        if path in self._original:
            raise ValueError(f"{path} is an original test and cannot become a factory test")
        self._factory.add(path)
        self._save_set(self._factory_path, self._factory)

    def unregister_factory_test(self, path: str) -> None:
        self._factory.discard(path.replace("\\", "/"))
        self._save_set(self._factory_path, self._factory)

    def is_factory_test(self, path: str) -> bool:
        return path.replace("\\", "/") in self._factory

    @property
    def original_tests(self) -> set[str]:
        return set(self._original)

    @property
    def factory_tests(self) -> set[str]:
        return set(self._factory)
