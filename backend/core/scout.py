"""Deterministic repo analysis and environment setup. Makes no model calls."""
from __future__ import annotations

import ast
import asyncio
import json
import re
import shlex
import shutil
import sys
import time
import tomllib
from pathlib import Path, PurePosixPath
from typing import Callable

from ..config import Settings
from ..models import RESULT_FILE, Event, ScoutResult, StackInfo, TestRun
from .git_manager import GitManager, is_test_path
from .test_results import merge_runs, run_process, run_tests, test_env

__all__ = ["scout", "ScoutResult", "StackInfo", "detect_stacks", "repo_files"]

IS_WINDOWS = sys.platform == "win32"
SKIP_DIRS = {"node_modules", ".git", ".factory", ".venv", "venv", "env", ".env", "__pycache__",
             "dist", "build", ".next", ".nuxt", "coverage", ".tox", ".nox", ".mypy_cache",
             ".pytest_cache", ".ruff_cache", "site-packages", ".idea", ".vscode", "target",
             "out", ".turbo", ".cache", "vendor", "bower_components"}
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock",
             "Pipfile.lock", "bun.lockb", "composer.lock", "Cargo.lock"}
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".pdf", ".zip", ".gz", ".tar",
              ".woff", ".woff2", ".ttf", ".eot", ".mp4", ".mp3", ".wav", ".so", ".dll", ".exe",
              ".pyc", ".bin", ".lockb", ".jar", ".class", ".db", ".sqlite", ".svg"}
SERVICE_PORTS = {"5432": "postgres", "6379": "redis", "3306": "mysql", "27017": "mongodb",
                 "9200": "elasticsearch", "5672": "rabbitmq", "11211": "memcached",
                 "9092": "kafka"}
_CONN_REFUSED = re.compile(
    r"(connection refused|ECONNREFUSED|could not connect to server|Connection to .* refused|"
    r"\[Errno 111\]|\[WinError 10061\]|No connection could be made|"
    r"Error 111 connecting|getaddrinfo ENOTFOUND|OperationalError: .*connect)", re.I)
MAX_STACK_DEPTH = 3

EmitFn = Callable[[Event], None]


# ---- file walk --------------------------------------------------------------------
async def repo_files(repo: Path) -> list[str]:
    """Tracked + untracked-but-not-ignored files (honours .gitignore), minus noise."""
    code, out, _, _ = await run_process(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], repo, 60)
    files = [f for f in out.split("\0") if f] if code == 0 else _walk(repo)
    keep = []
    for f in files:
        p = PurePosixPath(f)
        if any(part in SKIP_DIRS for part in p.parts[:-1]):
            continue
        if p.name in LOCKFILES or p.suffix.lower() in BINARY_EXT:
            continue
        keep.append(f)
    return sorted(set(keep))


def _walk(repo: Path) -> list[str]:
    out = []
    for p in repo.rglob("*"):
        if p.is_file() and not any(part in SKIP_DIRS for part in p.relative_to(repo).parts[:-1]):
            out.append(p.relative_to(repo).as_posix())
    return out


# ---- detection --------------------------------------------------------------------
PY_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "tox.ini", "noxfile.py")


def _is_py_root(name: str) -> bool:
    return name in PY_MARKERS or bool(re.match(r"requirements.*\.txt$", name))


def detect_stacks(repo: Path, files: list[str]) -> list[StackInfo]:
    py_roots: set[str] = set()
    node_roots: set[str] = set()
    for f in files:
        p = PurePosixPath(f)
        if len(p.parts) - 1 > MAX_STACK_DEPTH:
            continue
        root = str(p.parent) if str(p.parent) != "" else "."
        if p.name == "package.json":
            node_roots.add(root)
        elif _is_py_root(p.name):
            py_roots.add(root)
    # A Python root nested inside another one is usually a sub-package; keep the
    # outermost unless the nested one has its own pyproject/setup. A merged root's
    # requirement files move to its parent so they are still installed.
    kept = {r for r in py_roots if not any(
        o != r and _contains(o, r) and not _has_any(repo / r, ("pyproject.toml", "setup.py"))
        for o in py_roots)}
    merged = py_roots - kept
    stacks: list[StackInfo] = []
    for root in sorted(kept):
        st = _python_stack(repo, root, files)
        for m in sorted(merged):
            parent = max((k for k in kept if _contains(k, m)), key=len, default=None)
            if parent == root:
                st.requirements += [_rel_to_root(f, root) for f in _requirement_files(m, files)]
        if _has_python_tests(repo, root, files) or st.requirements:
            stacks.append(st)
    for root in sorted(node_roots):
        st = _node_stack(repo, root, files)
        if st is not None:
            stacks.append(st)
    if not stacks:
        # Python test files with no packaging metadata at all.
        if any(f.endswith(".py") and is_test_path(f) for f in files):
            stacks.append(_python_stack(repo, ".", files))
    return stacks


def _requirement_files(root: str, files: list[str]) -> list[str]:
    """requirements*.txt directly in `root`, plus requirements/*.txt."""
    out = []
    for f in files:
        p = PurePosixPath(f)
        parent = str(p.parent) if str(p.parent) else "."
        if parent == root and re.match(r"requirements.*\.txt$", p.name):
            out.append(f)
        elif parent == (f"{root}/requirements" if root != "." else "requirements") and \
                p.suffix == ".txt":
            out.append(f)
    # Install the base file before dev/test files that may "-r" it.
    return sorted(out, key=lambda f: (PurePosixPath(f).name != "requirements.txt", f))


def _rel_to_root(path: str, root: str) -> str:
    return path if root == "." else path[len(root.rstrip("/")) + 1:]


def _contains(outer: str, inner: str) -> bool:
    if outer == ".":
        return True
    return inner.startswith(outer.rstrip("/") + "/")


def _has_any(d: Path, names: tuple[str, ...]) -> bool:
    return any((d / n).exists() for n in names)


def _has_python_tests(repo: Path, root: str, files: list[str]) -> bool:
    return any(f.endswith(".py") and is_test_path(f) and _contains(root, f) for f in files) or \
        (repo / root / "pyproject.toml").exists() and "pytest" in \
        (repo / root / "pyproject.toml").read_text(encoding="utf-8", errors="replace")


def _test_dirs(root: str, files: list[str], pred: Callable[[str], bool]) -> list[str]:
    dirs: dict[str, int] = {}
    for f in files:
        if _contains(root, f) and pred(f) and is_test_path(f):
            d = str(PurePosixPath(f).parent)
            dirs[d] = dirs.get(d, 0) + 1
    return [d for d, _ in sorted(dirs.items(), key=lambda kv: -kv[1])][:5]


def _python_stack(repo: Path, root: str, files: list[str]) -> StackInfo:
    d = repo / root
    st = StackInfo(root=root, language="python", test_runner="pytest")
    st.test_dirs = _test_dirs(root, files, lambda f: f.endswith(".py"))
    st.requirements = [_rel_to_root(f, root) for f in _requirement_files(root, files)]
    found = project_pytest_args(repo, root)
    if found:
        source, args = found
        st.pytest_args, st.default_targets = _split_pytest_args(args, d)
        st.notes.append(f"pytest args from {source}: {' '.join(args)}")
    pyproject = _read_toml(d / "pyproject.toml")
    tool = pyproject.get("tool", {}) if pyproject else {}
    if "ruff" in tool or (d / "ruff.toml").exists() or (d / ".ruff.toml").exists():
        st.lint_cmd = ["{PYTHON}", "-m", "ruff", "check", "--no-fix", "--quiet"]
    elif (d / ".flake8").exists() or "flake8" in _read(d / "setup.cfg"):
        st.lint_cmd = ["{PYTHON}", "-m", "flake8"]
    if "mypy" in tool or (d / "mypy.ini").exists() or "[mypy" in _read(d / "setup.cfg"):
        st.typecheck_cmd = ["{PYTHON}", "-m", "mypy", "--no-error-summary"]
        st.typecheck_takes_files = True
    return st


def _node_stack(repo: Path, root: str, files: list[str]) -> StackInfo | None:
    d = repo / root
    try:
        pkg = json.loads((d / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    scripts = pkg.get("scripts") or {}
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    test_script = scripts.get("test", "")
    if "no test specified" in test_script:
        test_script = ""
    runner = "unknown"
    if "vitest" in test_script or ("vitest" in deps and not test_script):
        runner = "vitest"
    elif "jest" in test_script or "react-scripts test" in test_script or \
            ("jest" in deps and not test_script):
        runner = "jest"
    elif test_script:
        runner = "npm"
    elif "vitest" in deps:
        runner = "vitest"
    elif "jest" in deps:
        runner = "jest"
    has_tests = any(_contains(root, f) and is_test_path(f) and
                    not f.endswith(".py") for f in files)
    untested = runner == "unknown" and not has_tests
    # A frontend with no tests still gets a stack when it can be built or typechecked,
    # so its changes are verified by the build and the typecheck instead of by nothing.
    if untested and not ("build" in scripts or
                         ((d / "tsconfig.json").exists() and "typescript" in deps)):
        return None
    st = StackInfo(root=root, language="node", test_runner=runner)
    st.test_dirs = _test_dirs(root, files, lambda f: not f.endswith(".py"))
    st.install_cmd = _node_install_cmds(d)[0]
    if untested:
        st.test_cmd, st.env = None, {}
        st.notes.append("no test runner; verified by build and typecheck only")
    else:
        st.test_cmd, st.env = _node_test_cmd(test_script, runner)
    if "react-scripts test" in test_script:
        st.test_runner = "jest"
    if (d / "tsconfig.json").exists() and "typescript" in deps:
        st.typecheck_cmd = ["{NODE_BIN:tsc}", "--noEmit", "-p", "tsconfig.json"]
    if "eslint" in deps and any((d / n).exists() for n in (
            "eslint.config.js", "eslint.config.mjs", "eslint.config.cjs", ".eslintrc",
            ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.json", ".eslintrc.yml")):
        st.lint_cmd = ["{NODE_BIN:eslint}"]
    if "build" in scripts:
        st.build_cmd = [_npm(), "run", "build"]
    return st


_SHELL_OPS = re.compile(r"&&|\|\||[;|<>`$]")
_VITEST_REPORT = ["--reporter=default", "--reporter=json", f"--outputFile.json={RESULT_FILE}"]
_JEST_REPORT = ["--ci", "--json", f"--outputFile={RESULT_FILE}"]


def _node_test_cmd(script: str, runner: str) -> tuple[list[str] | None, dict[str, str]]:
    """Build the test command from the repo's own `test` script, keeping its arguments
    (config files, project selection) and adding per-test JSON reporter flags."""
    report = _VITEST_REPORT if runner == "vitest" else _JEST_REPORT
    env: dict[str, str] = {}
    if script and not _SHELL_OPS.search(script):
        try:
            tokens = shlex.split(script)
        except ValueError:
            tokens = []
        if tokens and tokens[0] == "cross-env":
            tokens = tokens[1:]
        while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
            k, v = tokens.pop(0).split("=", 1)
            env[k] = v
        if tokens and tokens[0] in ("vitest", "jest"):
            args = [a for a in tokens[1:] if a not in ("--watch", "--watchAll", "-w")]
            if tokens[0] == "vitest":
                if args[:1] in (["watch"], ["dev"]):
                    args = args[1:]
                if args[:1] != ["run"]:
                    args = ["run", *args]
            return [f"{{NODE_BIN:{tokens[0]}}}", *args, *report], env
    if runner in ("vitest", "jest") and script:
        # Wrapped or chained script: npm forwards extra args to the script's command.
        extra = ["--watchAll=false"] if "react-scripts" in script else []
        return [_npm(), "test", "--", *extra, *report], env
    if runner == "vitest":
        return ["{NODE_BIN:vitest}", "run", *report], env
    if runner == "jest":
        return ["{NODE_BIN:jest}", *report], env
    if runner == "npm":
        return [_npm(), "test"], env
    return None, env


_PYTEST_CALL = re.compile(r"(?:^|\s)(?:python3?\s+-m\s+|poetry run\s+|uv run\s+)?pytest\b([^&|;]*)")


def project_pytest_args(repo: Path, root: str) -> tuple[str, list[str]] | None:
    """pytest arguments the project itself uses: Makefile test target, tox commands,
    then CI workflow run steps."""
    d = repo / root
    sources: list[tuple[str, str]] = []
    mk = _read(d / "Makefile")
    m = re.search(r"^test[^\n:]*:[^\n]*\n((?:\t[^\n]*\n?)+)", mk, re.M)
    if m:
        sources.append(("Makefile", m.group(1)))
    tox = _read(d / "tox.ini")
    m = re.search(r"^commands\s*=\s*((?:.*\n?)(?:[ \t]+.*\n?)*)", tox, re.M)
    if m:
        sources.append(("tox.ini", m.group(1)))
    nox = _read(d / "noxfile.py")
    m = re.search(r"session\.run\(\s*['\"]pytest['\"]\s*,?([^)]*)\)", nox)
    if m:
        sources.append(("noxfile.py", "pytest " + " ".join(re.findall(r"['\"]([^'\"]+)['\"]", m.group(1)))))
    for wf in sorted((repo / ".github" / "workflows").glob("*.y*ml")):
        sources.append((f".github/workflows/{wf.name}", _read(wf)))
    for source, text in sources:
        for line in text.splitlines():
            line = line.strip().lstrip("-").strip()
            if line.startswith("run:"):
                line = line[4:].strip()
            m = _PYTEST_CALL.search(line)
            if not m or "${{" in line or "$(" in line:
                continue
            try:
                args = shlex.split(m.group(1))
            except ValueError:
                continue
            return source, [a for a in args if "{posargs" not in a]
    return None


_PYTEST_DROP = ("--cov", "--junitxml", "--junit-xml", "--result-log", "--html", "--lf",
                "--last-failed", "--ff", "--sw", "--stepwise", "-p")


def _split_pytest_args(args: list[str], d: Path) -> tuple[list[str], list[str]]:
    """Separate options (kept for every run) from paths (only for full runs), dropping
    options that fight our reporter or make the exit code mean something else."""
    opts: list[str] = []
    paths: list[str] = []
    skip_next = False
    for i, a in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if a.startswith(_PYTEST_DROP) or a in ("-q", "-v", "-vv", "-s", "-x", "--exitfirst"):
            if a == "-p" and i + 1 < len(args):
                skip_next = True
            continue
        if not a.startswith("-") and (d / a.split("::")[0]).exists() and \
                (not opts or not opts[-1].startswith("-") or "=" in opts[-1] or
                 opts[-1] in ("-q",)):
            paths.append(a)
        else:
            opts.append(a)
    return opts, paths


def _node_install_cmds(d: Path) -> list[list[str]]:
    if (d / "pnpm-lock.yaml").exists() and shutil.which("pnpm"):
        return [[shutil.which("pnpm") or "pnpm", "install", "--frozen-lockfile"],
                [shutil.which("pnpm") or "pnpm", "install"]]
    if (d / "yarn.lock").exists() and shutil.which("yarn"):
        return [[shutil.which("yarn") or "yarn", "install", "--frozen-lockfile"],
                [shutil.which("yarn") or "yarn", "install"]]
    npm = _npm()
    flags = ["--no-audit", "--no-fund"]
    if (d / "package-lock.json").exists():
        return [[npm, "ci", *flags], [npm, "install", *flags]]
    return [[npm, "install", *flags]]


def _npm() -> str:
    return shutil.which("npm") or "npm"


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _read_toml(p: Path) -> dict | None:
    try:
        return tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return None


def ci_install_steps(repo: Path) -> list[list[str]]:
    """`pip install ...` run steps from GitHub Actions workflows, tokenized."""
    steps: list[list[str]] = []
    for wf in sorted((repo / ".github" / "workflows").glob("*.y*ml")):
        for line in _read(wf).splitlines():
            line = line.strip().lstrip("-").strip()
            if line.startswith("run:"):
                line = line[4:].strip()
            for part in re.split(r"&&|;", line):
                part = part.strip()
                m = re.match(r"^(?:python3? -m )?pip3? install (.+)$", part)
                if m and "${{" not in part:
                    try:
                        args = shlex.split(m.group(1))
                    except ValueError:
                        continue
                    args = [a for a in args if a not in ("--user",)]
                    args = _editable(args)
                    if _installs_project(args) and args not in steps:
                        steps.append(args)
    return steps


def _installs_project(args: list[str]) -> bool:
    """True for steps that install the project or a requirements file, not tooling
    such as `pip install --upgrade pip` or `pip install tox`."""
    return any(a in ("-r", "--requirement", "-e", "--editable", "-c") or
               a.startswith((".", "-r", "--requirement=", "-e", "--editable=")) or
               "requirements" in a for a in args)


def _editable(args: list[str]) -> list[str]:
    """`pip install .[test]` copies the code into site-packages, so tests would import a
    stale copy after the agent edits it. Install local paths in editable mode."""
    out: list[str] = []
    prev = ""
    for a in args:
        local = a == "." or a.startswith((".[", "./"))
        if local and prev not in ("-e", "--editable", "-r", "--requirement", "-c"):
            out += ["-e", a]
        else:
            out.append(a)
        prev = a
    return out


# ---- install -----------------------------------------------------------------------
def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


async def _python_env(repo: Path, stack: StackInfo, settings: Settings,
                      log: Callable[[str], None]) -> str | None:
    d = repo / stack.root
    for name in (".venv", "venv", "env"):
        py = _venv_python(d / name)
        if py.exists():
            stack.notes.append(f"using repo virtualenv {stack.root}/{name}")
            return str(py)
    venv = repo / ".factory" / ("venv" if stack.root == "." else f"venv-{_slug(stack.root)}")
    py = _venv_python(venv)
    if py.exists():
        return str(py)
    uv = shutil.which("uv")
    cmd = [uv, "venv", "--seed", str(venv)] if uv else [sys.executable, "-m", "venv", str(venv)]
    code, out, _, _ = await run_process(cmd, repo, settings.INSTALL_TIMEOUT_SEC)
    if code != 0 or not py.exists():
        log(f"venv creation failed: {out[-500:]}")
        return None
    return str(py)


def _slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-") or "root"


def _pip(python: str) -> list[str]:
    uv = shutil.which("uv")
    return [uv, "pip", "install", "--python", python] if uv else [python, "-m", "pip", "install"]


async def _install_python(repo: Path, stack: StackInfo, settings: Settings,
                          log: Callable[[str], None]) -> bool:
    """Install everything the tests may need: CI install steps, then the project itself
    (editable, with a test extra), then every requirements file. Each step is tried; the
    stack is ok when the project and its requirements installed and pytest runs."""
    python = await _python_env(repo, stack, settings, log)
    if python is None:
        return False
    stack.python = python
    d = repo / stack.root
    deadline = time.monotonic() + settings.INSTALL_TIMEOUT_SEC
    done: list[str] = []

    async def pip(args: list[str]) -> bool:
        remaining = int(deadline - time.monotonic())
        if remaining <= 0:
            stack.notes.append(f"install skipped (time budget spent): {' '.join(args)}")
            return False
        code, out, timed_out, _ = await run_process([*_pip(python), *args], d, remaining,
                                                    test_env())
        log(f"install {' '.join(args)} -> {code}{' (timeout)' if timed_out else ''}")
        if code == 0:
            done.append(" ".join(args))
            return True
        tail = out.strip().splitlines()[-1:] if out.strip() else []
        stack.notes.append(f"install failed: {' '.join(args)}: {tail}")
        return False

    project_ok = True
    has_project = (d / "pyproject.toml").exists() or (d / "setup.py").exists()
    project_installed = False
    if stack.root == ".":
        for args in ci_install_steps(repo):
            if await pip(args) and any(a in ("-e", "--editable") for a in args):
                project_installed = True
    if has_project and not project_installed:
        pyproject = _read_toml(d / "pyproject.toml") or {}
        extras = (pyproject.get("project") or {}).get("optional-dependencies") or {}
        attempts = [["-e", f".[{e}]"] for e in ("test", "tests", "testing", "dev") if e in extras][:1]
        attempts.append(["-e", "."])
        project_ok = False
        for args in attempts:
            if await pip(args):
                project_ok = True
                break
    reqs_ok = True
    if stack.requirements:
        if not await pip([a for r in stack.requirements for a in ("-r", r)]):
            # One bad file should not block the others.
            results = [await pip(["-r", r]) for r in stack.requirements]
            reqs_ok = all(results)
    # pytest must be importable, whatever the project declared.
    code, _, _, _ = await run_process([python, "-m", "pytest", "--version"], d, 60)
    if code != 0 and not await pip(["pytest"]):
        return False
    stack.install_cmd = [*_pip(python), "|".join(done)] if done else None
    return project_ok and reqs_ok


def workspace_root(repo: Path, d: Path) -> Path | None:
    """The enclosing JS workspace root of package dir `d` (pnpm-workspace.yaml, or a
    package.json with "workspaces" next to a lockfile), if `d` is a member below it."""
    repo, d = Path(repo).resolve(), Path(d).resolve()
    for base in d.parents:
        if base == repo.parent:
            break
        if (base / "pnpm-workspace.yaml").exists():
            return base
        pj = base / "package.json"
        if pj.exists() and '"workspaces"' in _read(pj) and any(
                (base / lf).exists() for lf in ("pnpm-lock.yaml", "yarn.lock",
                                                "package-lock.json")):
            return base
        if base == repo:
            break
    return None


async def _install_node(repo: Path, stack: StackInfo, settings: Settings,
                        log: Callable[[str], None]) -> bool:
    d = repo / stack.root
    ws = workspace_root(repo, d)
    if ws is not None:
        # A workspace member is installed by the root's lockfile; installing it alone (npm
        # with no lockfile) would write a stray lockfile and fight the workspace's links.
        rel = ws.relative_to(Path(repo).resolve()).as_posix() or "."
        if not (ws / "node_modules").exists():
            ok = await _install_node(repo, StackInfo(root=rel, language="node"), settings, log)
            if not ok:
                return False
        log(f"install {stack.root}: workspace member, installed from {rel}")
        return (d / "node_modules").exists() or (ws / "node_modules").exists()
    remaining = settings.INSTALL_TIMEOUT_SEC
    for cmd in _node_install_cmds(d):
        code, out, timed_out, secs = await run_process(cmd, d, remaining, test_env())
        remaining -= int(secs)
        log(f"install {' '.join(cmd[1:])} -> {code}{' (timeout)' if timed_out else ''}")
        if code == 0:
            stack.install_cmd = cmd
            return True
        stack.notes.append(f"install failed: {' '.join(cmd[1:])}: {out.strip().splitlines()[-1:]}")
        if remaining <= 0:
            break
    return (d / "node_modules").exists()


def node_bin(d: Path, name: str) -> list[str] | None:
    """Resolve a package binary to `node <script>`, avoiding .cmd shims and npx."""
    pkg_names = {"tsc": "typescript"}
    pkg = pkg_names.get(name, name)
    for base in (d, *d.parents):
        pj = base / "node_modules" / pkg / "package.json"
        if pj.exists():
            try:
                meta = json.loads(pj.read_text(encoding="utf-8"))
            except ValueError:
                break
            binf = meta.get("bin")
            script = binf.get(name) if isinstance(binf, dict) else binf
            if script:
                return [shutil.which("node") or "node", str((pj.parent / script).resolve())]
        if (base / ".git").exists():
            break
    return None


def resolve_commands(repo: Path, stack: StackInfo) -> None:
    """Replace {PYTHON} and {NODE_BIN:x} placeholders with real executables."""
    d = repo / stack.root

    def resolve(cmd: list[str] | None) -> list[str] | None:
        if not cmd:
            return cmd
        out: list[str] = []
        for a in cmd:
            if a == "{PYTHON}":
                if not stack.python:
                    return None
                out.append(stack.python)
            elif a.startswith("{NODE_BIN:"):
                b = node_bin(d, a[len("{NODE_BIN:"):-1])
                if b is None:
                    return None
                out.extend(b)
            else:
                out.append(a)
        return out

    if stack.language == "python" and stack.python:
        stack.test_cmd = [stack.python, "-m", "pytest", "-p", "no:cacheprovider", "-q",
                          f"--junitxml={RESULT_FILE}", "-o", "junit_family=xunit1",
                          *stack.pytest_args]
    else:
        resolved = resolve(stack.test_cmd)
        if resolved is None and stack.test_cmd and stack.test_runner in ("vitest", "jest"):
            # Binary not installed locally: fall back to the npm script (coarse).
            stack.notes.append(f"{stack.test_runner} binary not found; using npm test")
            stack.test_runner = "npm"
            resolved = [_npm(), "test"]
        stack.test_cmd = resolved
    stack.lint_cmd = resolve(stack.lint_cmd)
    stack.typecheck_cmd = resolve(stack.typecheck_cmd)


# ---- services ----------------------------------------------------------------------
async def start_services(repo: Path, settings: Settings, log: Callable[[str], None]) -> list[str]:
    files = [p for pat in ("docker-compose*.yml", "docker-compose*.yaml", "compose.yml",
                           "compose.yaml") for p in repo.glob(pat)]
    docker = shutil.which("docker")
    if not files or not docker:
        return []
    code, _, _, _ = await run_process([docker, "info"], repo, 20)
    if code != 0:
        log("docker not running; tests needing services will be marked env_blocked")
        return []
    started = []
    for f in files:
        # --wait blocks until containers are running/healthy (Compose v2.1+).
        code, out, _, _ = await run_process(
            [docker, "compose", "-f", str(f), "up", "-d", "--wait", "--wait-timeout", "120"],
            repo, settings.INSTALL_TIMEOUT_SEC)
        if code != 0 and "unknown flag" in out:
            code, out, _, _ = await run_process([docker, "compose", "-f", str(f), "up", "-d"],
                                                repo, settings.INSTALL_TIMEOUT_SEC)
        log(f"docker compose {f.name} up -> {code}")
        if code == 0:
            started.append(f.name)
            await _wait_ports(_compose_ports(_read(f)), timeout_s=90)
    return started


def _compose_ports(text: str) -> list[int]:
    ports = set()
    for m in re.finditer(r"""^\s*-\s*["']?(?:[\d.]+:)?(\d{2,5}):\d{2,5}""", text, re.M):
        ports.add(int(m.group(1)))
    return sorted(ports)


async def _wait_ports(ports: list[int], timeout_s: float) -> None:
    """Poll published ports until they accept connections (bounded)."""
    deadline = time.monotonic() + timeout_s
    for port in ports:
        while time.monotonic() < deadline:
            try:
                _, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 2)
                w.close()
                break
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(1)


def env_blocked_ids(run: TestRun) -> set[str]:
    out = set()
    for r in run.results:
        if r.outcome in ("failed", "error") and (
                _CONN_REFUSED.search(r.message) or
                any(re.search(rf"[:\s]{port}\b", r.message) and "refused" in r.message.lower()
                    for port in SERVICE_PORTS)):
            out.add(r.id)
    return out


# ---- repo map ----------------------------------------------------------------------
def _tree(files: list[str], max_depth: int = 3, max_lines: int = 120) -> str:
    dirs: dict[str, int] = {}
    for f in files:
        parts = PurePosixPath(f).parts
        for i in range(1, min(len(parts), max_depth + 1)):
            key = "/".join(parts[:i]) + "/"
            dirs[key] = dirs.get(key, 0) + 1
        if len(parts) <= max_depth:
            dirs[f] = 0
    lines = []
    for path in sorted(dirs):
        depth = path.rstrip("/").count("/")
        name = path.rstrip("/").split("/")[-1] + ("/" if path.endswith("/") else "")
        suffix = f"  ({dirs[path]} files)" if path.endswith("/") else ""
        lines.append("  " * depth + name + suffix)
        if len(lines) >= max_lines:
            lines.append("  ...")
            break
    return "\n".join(lines)


_JS_SYMBOL = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:async\s+)?(?:function\*?|class|const|let|var|interface|type|enum)"
    r"\s+([A-Za-z_$][\w$]*)", re.M)
_JS_ROUTE = re.compile(r"\b(?:app|router|server)\.(get|post|put|patch|delete)\(\s*['\"`]([^'\"`]+)",
                       re.I)
_PY_ROUTE = re.compile(r"@\w+\.(get|post|put|patch|delete|route)\(\s*['\"]([^'\"]+)", re.I)


def symbol_map(repo: Path, files: list[str], max_tokens: int) -> str:
    budget = max_tokens * 4
    lines: list[str] = []
    src = [f for f in files if not is_test_path(f) and
           f.endswith((".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"))]
    src.sort(key=lambda f: (f.count("/"), f))
    used = 0
    for f in src:
        text = _read(repo / f)
        if not text or len(text) > 400_000:
            continue
        syms: list[str] = []
        if f.endswith(".py"):
            try:
                tree = ast.parse(text)
            except Exception:  # SyntaxError, ValueError, RecursionError on generated code
                continue
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    methods = [n.name for n in node.body
                               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                               and not n.name.startswith("_")]
                    syms.append(f"class {node.name}" + (f"({', '.join(methods[:8])})" if methods else ""))
                elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and \
                        not node.name.startswith("_"):
                    args = [a.arg for a in node.args.args]
                    syms.append(f"def {node.name}({', '.join(args)})")
            syms += [f"{m.group(1).upper()} {m.group(2)}" for m in _PY_ROUTE.finditer(text)]
        else:
            syms += [m.group(1) for m in _JS_SYMBOL.finditer(text)]
            syms += [f"{m.group(1).upper()} {m.group(2)}" for m in _JS_ROUTE.finditer(text)]
        if not syms:
            continue
        line = f"- `{f}`: " + "; ".join(dict.fromkeys(syms))
        if used + len(line) > budget:
            lines.append(f"- ... ({len(src)} source files, map truncated)")
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


def exemplars(repo: Path, files: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}

    def first(pred: Callable[[str], bool]) -> str | None:
        return next((f for f in files if pred(f)), None)

    route = first(lambda f: f.endswith((".py", ".js", ".ts")) and not is_test_path(f) and
                  bool(_PY_ROUTE.search(_read(repo / f)) or _JS_ROUTE.search(_read(repo / f))))
    comp = first(lambda f: f.endswith((".jsx", ".tsx")) and not is_test_path(f) and
                 PurePosixPath(f).name[:1].isupper())
    test = first(is_test_path)
    auth = first(lambda f: "auth" in f.lower() and not is_test_path(f) and
                 f.endswith((".py", ".js", ".ts", ".tsx", ".jsx")))
    for k, v in (("route_or_handler", route), ("ui_component", comp), ("test_file", test),
                 ("auth_module", auth)):
        if v:
            out[k] = v
    return out


def write_repo_map(repo: Path, files: list[str], result: ScoutResult, settings: Settings) -> str:
    lines = ["# Repo map", "", "## Tree", "", "```text", _tree(files), "```", "", "## Stacks", ""]
    for st in result.stacks:
        lines.append(f"### `{st.root}` ({st.language}, runner: {st.test_runner})")
        for label, cmd in (("install", st.install_cmd), ("test", st.test_cmd),
                           ("lint", st.lint_cmd), ("typecheck", st.typecheck_cmd),
                           ("build", st.build_cmd)):
            if cmd:
                lines.append(f"- {label}: `{' '.join(_short(c, repo) for c in cmd)}`")
        for n in st.notes:
            lines.append(f"- note: {n}")
        lines.append("")
    b = result.baseline
    lines += ["## Baseline", "",
              f"- passed: {b.n_passed}, failed: {len(result.known_failing)}, "
              f"env-blocked: {len(result.env_blocked)}, duration: {result.full_suite_seconds:.1f}s",
              f"- test strategy: {result.test_strategy}"]
    if b.coarse:
        lines.append(f"- coarse result (no per-test output): {b.summary_counts}")
    if result.known_failing:
        lines.append("- known failing (ignored by the regression guard): " +
                     ", ".join(f"`{t}`" for t in sorted(result.known_failing)[:20]))
    lines += ["", "## Test conventions", ""]
    for st in result.stacks:
        lines.append(f"- `{st.root}`: {st.test_runner}; test dirs: "
                     + (", ".join(f"`{d}`" for d in st.test_dirs) or "none found"))
    ex = exemplars(repo, files)
    if ex.get("test_file"):
        lines.append(f"- example test file: `{ex['test_file']}`")
    lines.append("- new factory tests: `test_forgeline_<slug>.py` (Python) or "
                 "`<slug>.forgeline.test.<ext>` (JS) next to existing tests")
    lines += ["", "## Exemplars", ""]
    lines += [f"- {k}: `{v}`" for k, v in ex.items()] or ["- none found"]
    lines += ["", "## Symbols", "", symbol_map(repo, files, settings.SYMBOL_MAP_MAX_TOKENS), ""]
    text = "\n".join(lines)
    (repo / ".factory" / "REPO_MAP.md").write_text(text, encoding="utf-8")
    return text


def _short(arg: str, repo: Path) -> str:
    try:
        p = Path(arg)
        if p.is_absolute():
            return p.relative_to(repo).as_posix()
    except ValueError:
        return Path(arg).name if "/" in arg or "\\" in arg else arg
    return arg


# ---- main entry --------------------------------------------------------------------
async def scout(repo: Path, git: GitManager, settings: Settings,
                emit: EmitFn | None = None) -> ScoutResult:
    repo = Path(repo).resolve()
    factory = repo / ".factory"
    factory.mkdir(exist_ok=True)

    def log(msg: str) -> None:
        if emit:
            emit(Event(type="scout", data={"message": msg}))

    files = await repo_files(repo)
    dirty_before = await _dirty_paths(repo)
    stacks = detect_stacks(repo, files)
    log(f"detected stacks: {[(s.root, s.language, s.test_runner) for s in stacks]}")

    install_results = []
    for st in stacks:
        ok = await (_install_python if st.language == "python" else _install_node)(
            repo, st, settings, log)
        install_results.append(ok)
        resolve_commands(repo, st)
    install_ok = bool(stacks) and all(install_results)
    await _keep_git_clean(repo, dirty_before, log)

    services = await start_services(repo, settings, log)

    runs: dict[str, TestRun] = {}
    for st in stacks:
        await _check_static_tools(repo, st, settings)
        if not st.test_cmd:
            continue
        run = await run_tests(st, targets=None, timeout_s=settings.TEST_TIMEOUT_SEC, repo=repo)
        runs[st.root] = run
        if emit:
            emit(Event(type="test_run", data={"stage": "SCOUT", "stack": st.root,
                                              "passed": run.n_passed, "failed": run.n_failed,
                                              "exit_code": run.exit_code, "coarse": run.coarse,
                                              "seconds": run.duration_s}))
    full_secs = sum(r.duration_s for r in runs.values())
    await _keep_git_clean(repo, dirty_before, log)
    baseline = merge_runs(list(runs.values())) if runs else TestRun(exit_code=None)
    env_blocked = env_blocked_ids(baseline)
    known_failing = baseline.failed_ids - env_blocked
    timed_out = any(r.timed_out for r in runs.values())
    strategy = "full" if full_secs <= settings.FULL_SUITE_MAX_SEC and not timed_out else "targeted"
    result = ScoutResult(stacks=stacks, install_ok=install_ok, baseline=baseline,
                         baseline_runs=runs, known_failing=known_failing,
                         env_blocked=env_blocked, full_suite_seconds=round(full_secs, 2),
                         test_strategy=strategy, services_started=services)
    write_repo_map(repo, files, result, settings)
    (factory / "baseline.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    log(f"baseline: {baseline.n_passed} passed, {len(known_failing)} known failing, "
        f"{len(env_blocked)} env-blocked, strategy={strategy}")
    return result


async def _check_static_tools(repo: Path, st: StackInfo, settings: Settings) -> None:
    """A typecheck is used as a gate only if it is runnable and green at baseline."""
    d = repo / st.root
    if st.typecheck_cmd:
        cmd = [*st.typecheck_cmd, "."] if st.typecheck_takes_files else st.typecheck_cmd
        code, _, timed_out, _ = await run_process(cmd, d, settings.TEST_TIMEOUT_SEC)
        if code != 0 or timed_out:
            st.notes.append("typecheck missing or failing at baseline; not used as a gate")
            st.typecheck_cmd = None
    if st.build_cmd:
        if not settings.VERIFY_BUILD:
            st.build_cmd = None
        else:
            code, _, timed_out, _ = await run_process(st.build_cmd, d, settings.BUILD_TIMEOUT_SEC)
            if code != 0 or timed_out:
                st.notes.append("build failing or too slow at baseline; not used as a gate")
                st.build_cmd = None
    if st.lint_cmd:
        version_cmd = ([*st.lint_cmd, "--version"] if st.language == "node"
                       else [*st.lint_cmd[:3], "--version"])
        code, _, _, _ = await run_process(version_cmd, d, 60)
        if code != 0:
            st.notes.append("lint tool not runnable; lint skipped")
            st.lint_cmd = None


async def _dirty_paths(repo: Path) -> set[str]:
    code, out, _, _ = await run_process(
        ["git", "status", "--porcelain", "-z", "--untracked-files=normal"], repo, 60)
    if code != 0:
        return set()
    return {e[3:] for e in out.split("\0") if len(e) > 3}


async def _keep_git_clean(repo: Path, before: set[str], log: Callable[[str], None]) -> None:
    """Undo what installs and test runs did to git status, never touching changes that
    were there before scouting: restore modified tracked files (lockfiles rewritten by
    `npm install`) and exclude new untracked artifacts (egg-info, .coverage, test DBs)."""
    code, out, _, _ = await run_process(
        ["git", "status", "--porcelain", "-z", "--untracked-files=normal"], repo, 60)
    if code != 0:
        return
    restore, exclude = [], []
    for e in out.split("\0"):
        if len(e) <= 3 or e[3:] in before:
            continue
        status, path = e[:2], e[3:]
        if status == "??":
            exclude.append(path)
        elif "R" not in status:
            restore.append(path)
    if restore:
        await run_process(["git", "checkout", "--", *restore], repo, 60)
        log(f"restored files changed by install or tests: {restore}")
    if exclude:
        ex = repo / ".git" / "info" / "exclude"
        text = ex.read_text(encoding="utf-8") if ex.exists() else ""
        lines = set(text.splitlines())
        add = [f"/{p}" for p in exclude if f"/{p}" not in lines]
        if add:
            if text and not text.endswith("\n"):
                text += "\n"
            ex.write_text(text + "\n".join(add) + "\n", encoding="utf-8")
            log(f"excluded install/test artifacts from git: {add}")


def load_scout(repo: Path) -> ScoutResult | None:
    p = Path(repo) / ".factory" / "baseline.json"
    try:
        return ScoutResult.model_validate_json(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
