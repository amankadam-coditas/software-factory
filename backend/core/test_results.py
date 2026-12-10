"""Run a stack's tests and parse per-test results (JUnit XML, jest/vitest JSON)."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

from ..models import RESULT_FILE, StackInfo, TestResult, TestRun
from .proc import ProcessTree, spawn_kwargs

IS_WINDOWS = sys.platform == "win32"
MESSAGE_MAX = 6000
OUTPUT_TAIL = 8000
OUTPUT_KEEP = 256 * 1024
READ_GRACE_S = 3.0


def _posix(path: str) -> str:
    return path.replace("\\", "/")


def _join(root: str, rel: str) -> str:
    rel = _posix(rel)
    if root in ("", "."):
        return rel
    return f"{_posix(root).rstrip('/')}/{rel}"


# ---- parsers ---------------------------------------------------------------------
def parse_junit(xml_path: Path, root: str = ".", root_dir: Path | None = None) -> list[TestResult]:
    """Parse pytest JUnit XML. IDs look like pytest node IDs relative to the repo:
    `tests/test_x.py::Class::test`.

    The module path comes from `classname` (the module the test was collected from),
    resolved against real files under `root_dir` when given. xunit1's `file` attribute
    names where the test was *defined*, which collides for inherited tests, so it is
    only a fallback."""
    tree = ET.parse(xml_path)
    out: list[TestResult] = []
    for case in tree.iter("testcase"):
        name = case.get("name", "")
        classname = case.get("classname", "")
        file, parts = _split_classname(classname, case.get("file"), root_dir)
        rel = _join(root, file) if file else None
        node = "::".join([rel or classname or "<unknown>", *parts, name])
        outcome, message = "passed", ""
        for tag, kind in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
            el = case.find(tag)
            if el is not None:
                outcome = kind
                message = ((el.get("message") or "") + "\n" + (el.text or "")).strip()
                break
        try:
            dur = float(case.get("time") or 0)
        except ValueError:
            dur = 0.0
        out.append(TestResult(id=node, file=rel, name=name, outcome=outcome,
                              message=message[:MESSAGE_MAX], duration_s=dur))
    return _dedupe_ids(out)


def _split_classname(classname: str, file_attr: str | None,
                     root_dir: Path | None) -> tuple[str | None, list[str]]:
    segs = [p for p in classname.split(".") if p]
    if root_dir is not None and segs:
        # Longest dotted prefix that is a real module file wins.
        for k in range(len(segs), 0, -1):
            cand = "/".join(segs[:k]) + ".py"
            if (Path(root_dir) / cand).is_file():
                return cand, segs[k:]
    if file_attr:
        f = _posix(file_attr)
        module = f[:-3].replace("/", ".") if f.endswith(".py") else f
        if classname == module:
            return f, []
        if classname.startswith(module + "."):
            return f, classname[len(module) + 1:].split(".")
    # No file on disk to check: trailing CamelCase segments are classes.
    cls: list[str] = []
    while segs and segs[-1][:1].isupper():
        cls.insert(0, segs.pop())
    return ("/".join(segs) + ".py" if segs else (_posix(file_attr) if file_attr else None)), cls


def _dedupe_ids(results: list[TestResult]) -> list[TestResult]:
    """Two results must never share an ID, or a known failure could mask a new one.
    Later duplicates get a stable ` #2`, ` #3` suffix in collection order."""
    seen: dict[str, int] = {}
    for r in results:
        n = seen.get(r.id, 0) + 1
        seen[r.id] = n
        if n > 1:
            r.id = f"{r.id} #{n}"
    return results


_JEST_STATUS = {"passed": "passed", "failed": "failed", "pending": "skipped",
                "skipped": "skipped", "todo": "skipped", "disabled": "skipped"}


def parse_jest_json(path: Path, root_dir: Path | None = None, root: str = ".") -> list[TestResult]:
    """Parse jest `--json` or vitest `--reporter=json` output. `root_dir` is the absolute
    stack directory used to make file paths relative; `root` is its path in the repo."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    out: list[TestResult] = []
    for suite in data.get("testResults", []):
        abs_name = suite.get("name") or suite.get("testFilePath") or ""
        rel_file = _rel(abs_name, root_dir)
        file = _join(root, rel_file)
        assertions = suite.get("assertionResults") or suite.get("testResults") or []
        if not assertions and suite.get("status") == "failed":
            # The file failed to load or run at all.
            out.append(TestResult(id=f"{file}::<suite>", file=file, name="<suite>",
                                  outcome="error",
                                  message=(suite.get("message") or "")[:MESSAGE_MAX]))
            continue
        for a in assertions:
            title = a.get("title", "")
            full = a.get("fullName") or " ".join([*a.get("ancestorTitles", []), title]).strip()
            status = _JEST_STATUS.get(a.get("status", ""), "failed")
            msg = "\n".join(a.get("failureMessages") or [])
            dur = (a.get("duration") or 0) / 1000.0
            out.append(TestResult(id=f"{file}::{full}", file=file, name=full, outcome=status,
                                  message=msg[:MESSAGE_MAX], duration_s=dur))
    return _dedupe_ids(out)


def _rel(path: str, root_dir: Path | None) -> str:
    if not path:
        return "<unknown>"
    p = Path(path)
    if root_dir is not None and p.is_absolute():
        try:
            return _posix(os.path.relpath(p.resolve(), Path(root_dir).resolve()))
        except ValueError:  # different drive on Windows
            pass
    return _posix(path)


# ---- coarse fallback -------------------------------------------------------------
_COUNT_PATTERNS = [
    # pytest: "1 failed, 2 passed, 1 error in 0.1s"
    re.compile(r"(\d+) (passed|failed|errors?|skipped)\b"),
    # jest: "Tests:       1 failed, 2 passed, 3 total"
    re.compile(r"Tests:.*?(\d+) (passed|failed)"),
    # vitest: "Tests  1 failed | 2 passed (3)"
    re.compile(r"(\d+) (passed|failed)\s*[|(]"),
]
_ALIASES = [(re.compile(r"(\d+) passing\b"), "passed"), (re.compile(r"(\d+) failing\b"), "failed"),
            (re.compile(r"^# pass\s+(\d+)", re.M), "passed"),
            (re.compile(r"^# fail\s+(\d+)", re.M), "failed")]


def summary_counts(text: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    tail = "\n".join(text.splitlines()[-40:])
    for pat in _COUNT_PATTERNS:
        for m in pat.finditer(tail):
            kind = m.group(2).rstrip("s") if m.group(2).startswith("error") else m.group(2)
            counts[kind] = max(counts.get(kind, 0), int(m.group(1)))
    for pat, kind in _ALIASES:  # mocha "3 passing / 1 failing", TAP "# pass 3"
        for m in pat.finditer(tail):
            counts[kind] = max(counts.get(kind, 0), int(m.group(1)))
    return counts


def summary_line(text: str) -> str:
    for line in reversed(text.splitlines()):
        if re.search(r"\b\d+ (passed|failed)\b", line):
            return line.strip()
    return ""


# ---- running ---------------------------------------------------------------------
def build_command(stack: StackInfo, targets: list[str] | None, result_file: Path) -> list[str]:
    if not stack.test_cmd:
        raise ValueError(f"no test command for stack {stack.root}")
    cmd = [a.replace(RESULT_FILE, str(result_file)) for a in stack.test_cmd]
    if not targets:
        return cmd + list(stack.default_targets)
    if targets:
        rel = [_strip_root(t, stack.root) for t in targets]
        if stack.test_runner == "jest":
            cmd += ["--runTestsByPath", *[t.split("::")[0] for t in rel]]
        elif stack.test_runner == "vitest":
            cmd += sorted({t.split("::")[0] for t in rel})
        elif stack.test_runner == "npm":
            cmd += ["--", *sorted({t.split("::")[0] for t in rel})]
        else:
            cmd += rel
    return cmd


def _strip_root(target: str, root: str) -> str:
    t = _posix(target)
    if root not in ("", ".") and t.startswith(_posix(root).rstrip("/") + "/"):
        return t[len(_posix(root).rstrip("/")) + 1:]
    return t


def test_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PWD", None)
    env.update({"CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0", "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONIOENCODING": "utf-8"})
    env.update(extra or {})
    return env


async def run_process(cmd: list[str], cwd: Path, timeout_s: int,
                      env: dict[str, str] | None = None) -> tuple[int | None, str, bool, float]:
    """Run a command and own its whole process tree. Returns
    (exit_code, output, timed_out, seconds).

    The deadline applies to the main process, not to the pipe: a background child that
    inherited stdout (a dev server started by a test fixture) cannot stretch the run
    into a false timeout. Whatever is left of the tree is killed afterwards."""
    t0 = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(cwd), env=env or test_env(), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **spawn_kwargs())
    except (OSError, ValueError) as exc:
        return None, f"failed to start {cmd[0]}: {exc}", False, time.monotonic() - t0
    tree = ProcessTree(proc)
    buf = bytearray()

    async def pump() -> None:
        assert proc.stdout is not None
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                return
            buf.extend(chunk)
            if len(buf) > OUTPUT_KEEP * 2:
                del buf[:-OUTPUT_KEEP]

    reader = asyncio.create_task(pump())
    timed_out = False
    try:
        try:
            await asyncio.wait_for(proc.wait(), timeout_s)
        except asyncio.TimeoutError:
            timed_out = True
        try:  # drain what the main process wrote; do not wait on orphans holding the pipe
            await asyncio.wait_for(asyncio.shield(reader), READ_GRACE_S)
        except asyncio.TimeoutError:
            pass
    except asyncio.CancelledError:
        await asyncio.shield(tree.kill())
        reader.cancel()
        tree.close()
        raise
    await tree.kill()
    if not reader.done():
        try:
            await asyncio.wait_for(reader, 5)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            reader.cancel()
    tree.close()
    code = proc.returncode
    return code, buf.decode("utf-8", "replace"), timed_out, time.monotonic() - t0


async def kill_tree(proc: asyncio.subprocess.Process) -> None:
    await ProcessTree(proc).kill()


async def run_tests(stack: StackInfo, *, targets: list[str] | None, timeout_s: int,
                    repo: Path, results_dir: Path | None = None) -> TestRun:
    """Run the stack's tests (all, or `targets`) and return per-test results.
    Falls back to exit code + summary regex (`coarse=True`) without structured output."""
    repo = Path(repo)
    cwd = repo / stack.root if stack.root not in ("", ".") else repo
    results_dir = Path(results_dir or repo / ".factory" / "results")
    results_dir.mkdir(parents=True, exist_ok=True)
    ext = ".xml" if stack.test_runner == "pytest" else ".json"
    result_file = results_dir / f"{uuid.uuid4().hex[:12]}{ext}"
    cmd = build_command(stack, targets, result_file)
    code, output, timed_out, secs = await run_process(cmd, cwd, timeout_s, test_env(stack.env))
    run = TestRun(exit_code=code, timed_out=timed_out, duration_s=round(secs, 2),
                  output_tail=output[-OUTPUT_TAIL:], command=cmd, stack_root=stack.root)
    parsed = False
    if result_file.exists() and result_file.stat().st_size > 0:
        try:
            if stack.test_runner == "pytest":
                run.results = parse_junit(result_file, root=stack.root, root_dir=cwd)
            else:
                run.results = parse_jest_json(result_file, root_dir=cwd, root=stack.root)
            parsed = True
        except (ET.ParseError, ValueError, KeyError, OSError):
            parsed = False
    if not parsed:
        run.coarse = True
        run.summary_counts = summary_counts(output)
    return run


def merge_runs(runs: list[TestRun]) -> TestRun:
    """Combine per-stack runs into one view (exit code is the worst one)."""
    if len(runs) == 1:
        return runs[0]
    merged = TestRun(results=[r for run in runs for r in run.results],
                     timed_out=any(r.timed_out for r in runs),
                     coarse=any(r.coarse for r in runs),
                     duration_s=round(sum(r.duration_s for r in runs), 2),
                     output_tail="\n".join(r.output_tail[-2000:] for r in runs),
                     command=[" && ".join(" ".join(r.command) for r in runs)])
    codes = [r.exit_code for r in runs]
    merged.exit_code = None if None in codes else next((c for c in codes if c != 0), 0)
    counts: dict[str, int] = {}
    for r in runs:
        for k, v in r.summary_counts.items():
            counts[k] = counts.get(k, 0) + v
    merged.summary_counts = counts
    return merged


def test_file_of(test_id: str) -> str:
    return test_id.split("::", 1)[0]


def is_under(path: str, root: str) -> bool:
    if root in ("", "."):
        return True
    p = PurePosixPath(_posix(path))
    return PurePosixPath(_posix(root)) in (p, *p.parents)
