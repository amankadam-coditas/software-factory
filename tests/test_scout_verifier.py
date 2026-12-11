"""Integration tests: scout installs and baselines the fixture repos; the verifier judges
changes by test ID against that baseline. These run real installs (uv / npm)."""
from __future__ import annotations

import asyncio
import shutil

import pytest

from backend.core.git_manager import GitManager
from backend.core.scout import ci_install_steps, detect_stacks, load_scout, repo_files, scout
from backend.core.verifier import verify
from backend.models import Task
from tests.conftest import make_fixture_repo, make_settings

FAILING_TEST = "from calc import add\n\n\ndef test_known_broken():\n    assert add(1, 1) == 3\n"


def _task(**kw) -> Task:
    base = dict(id="T-01", title="t", description="d", target_files=["calc/ops.py"],
                test_targets=["tests/test_ops.py"])
    base.update(kw)
    return Task(**base)


async def _prepare(work, s):
    gm = GitManager(work, "origin", "main")
    base = await gm.setup()
    return gm, base, await scout(work, gm, s)


# Module-scoped and synchronous: installing a fixture repo is slow, so do it once.
@pytest.fixture(scope="module")
def py_env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("py")
    work, _ = make_fixture_repo(tmp, "py_app", files={"tests/test_broken.py": FAILING_TEST})
    s = make_settings(FULL_SUITE_MAX_SEC=90, INSTALL_TIMEOUT_SEC=300, TEST_TIMEOUT_SEC=120)
    gm, base, result = asyncio.run(_prepare(work, s))
    return work, gm, base, result, s


@pytest.fixture
async def py(py_env):
    work, gm, base, result, s = py_env
    yield py_env
    await gm.reset_hard(base)


async def test_scout_python_fixture(py):
    work, gm, base, result, s = py
    assert result.install_ok
    [st] = result.stacks
    assert st.language == "python" and st.test_runner == "pytest" and st.root == "."
    assert st.python and ".factory" in st.python
    ids = result.baseline.passed_ids
    assert ids == {"tests/test_ops.py::test_add", "tests/test_ops.py::test_subtract"}
    assert result.known_failing == {"tests/test_broken.py::test_known_broken"}
    assert result.test_strategy == "full"
    repo_map = (work / ".factory" / "REPO_MAP.md").read_text(encoding="utf-8")
    assert "## Test conventions" in repo_map and "def add(a, b)" in repo_map
    assert load_scout(work).known_failing == result.known_failing
    assert (await gm.is_clean())  # scouting leaves no trace in git status


async def test_verify_passes_clean_change(py):
    work, gm, base, result, s = py
    ops = work / "calc" / "ops.py"
    ops.write_text(ops.read_text() + "\n\ndef multiply(a, b):\n    return a * b\n")
    v = await verify(_task(base_sha=base), result, gm, full=True, settings=s)
    assert v.passed, v.error_excerpt
    assert not v.regressions


async def test_regression_detected_by_id_even_when_pass_count_rises(py):
    work, gm, base, result, s = py
    ops = work / "calc" / "ops.py"
    ops.write_text(ops.read_text().replace("return a - b", "return a + b"))
    new = "\n".join(f"def test_extra_{i}():\n    assert True\n" for i in range(5))
    (work / "tests" / "test_forgeline_extra.py").write_text(new)
    gm.register_factory_test("tests/test_forgeline_extra.py")
    v = await verify(_task(base_sha=base), result, gm, full=True, settings=s)
    assert v.run.n_passed > result.baseline.n_passed
    assert not v.passed
    assert v.regressions == ["tests/test_ops.py::test_subtract"]
    assert "test_subtract" in v.error_excerpt and "assert" in v.error_excerpt
    gm.unregister_factory_test("tests/test_forgeline_extra.py")


async def test_known_failing_test_does_not_fail_verdict(py):
    work, gm, base, result, s = py
    v = await verify(_task(base_sha=base), result, gm, full=True, settings=s)
    assert "tests/test_broken.py::test_known_broken" in v.run.failed_ids
    assert v.passed


async def test_editing_original_test_fails_verdict(py):
    work, gm, base, result, s = py
    t = work / "tests" / "test_ops.py"
    t.write_text(t.read_text() + "\n# harmless comment\n")
    v = await verify(_task(base_sha=base), result, gm, full=True, settings=s)
    assert not v.passed
    assert v.touched_original_tests == ["tests/test_ops.py"]


async def test_deleting_original_test_fails_verdict(py):
    work, gm, base, result, s = py
    (work / "tests" / "test_ops.py").unlink()
    v = await verify(_task(base_sha=base), result, gm, full=True, settings=s)
    assert not v.passed and "tests/test_ops.py" in v.touched_original_tests


async def test_targeted_run_only_runs_targets(py):
    work, gm, base, result, s = py
    (work / "tests" / "test_forgeline_mul.py").write_text(
        "from calc.ops import add\n\n\ndef test_new():\n    assert add(2, 2) == 4\n")
    task = _task(base_sha=base, test_targets=["tests/test_forgeline_mul.py"])
    v = await verify(task, result, gm, full=False, settings=s)
    assert v.passed, v.error_excerpt
    files = {r.file for r in v.run.results}
    assert files == {"tests/test_forgeline_mul.py"}


async def test_failing_new_test_is_a_new_failure(py):
    work, gm, base, result, s = py
    (work / "tests" / "test_forgeline_bad.py").write_text("def test_bad():\n    assert 1 == 2\n")
    task = _task(base_sha=base, test_targets=["tests/test_forgeline_bad.py"])
    v = await verify(task, result, gm, full=False, settings=s)
    assert not v.passed
    assert v.new_failures == ["tests/test_forgeline_bad.py::test_bad"]


async def test_missing_promised_target_fails(py):
    work, gm, base, result, s = py
    task = _task(base_sha=base, test_targets=["tests/test_forgeline_never.py"])
    v = await verify(task, result, gm, full=False, settings=s)
    assert not v.passed and any("not created" in f for f in v.new_failures)


async def test_collection_error_fails_verdict(py):
    work, gm, base, result, s = py
    ops = work / "calc" / "ops.py"
    ops.write_text("def add(a, b):\n    return a + b\nsyntax error here\n")
    v = await verify(_task(base_sha=base), result, gm, full=True, settings=s)
    assert not v.passed


# ---- node -------------------------------------------------------------------------
@pytest.fixture(scope="module")
def node_env(tmp_path_factory):
    if not shutil.which("npm"):
        pytest.skip("npm not available")
    tmp = tmp_path_factory.mktemp("node")
    work, _ = make_fixture_repo(tmp, "node_app")
    s = make_settings(INSTALL_TIMEOUT_SEC=300, TEST_TIMEOUT_SEC=120)
    gm, base, result = asyncio.run(_prepare(work, s))
    return work, gm, base, result, s


async def test_scout_node_fixture(node_env):
    work, gm, base, result, s = node_env
    assert result.install_ok
    [st] = result.stacks
    assert st.language == "node" and st.test_runner == "vitest"
    assert result.baseline.passed_ids == {"src/math.test.js::math adds",
                                          "src/math.test.js::math multiplies"}
    assert not result.baseline.coarse and not result.known_failing


async def test_node_regression_detected(node_env):
    work, gm, base, result, s = node_env
    src = work / "src" / "math.js"
    original = src.read_text()
    try:
        src.write_text(original.replace("return a * b", "return a * b + 1"))
        task = _task(base_sha=base, target_files=["src/math.js"],
                     test_targets=["src/math.test.js"])
        v = await verify(task, result, gm, full=False, settings=s)
        assert not v.passed
        assert v.regressions == ["src/math.test.js::math multiplies"]
    finally:
        await gm.reset_hard(base)


# ---- detection unit tests -----------------------------------------------------------
async def test_detects_monorepo_stacks(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={
        "backend/pyproject.toml": "[project]\nname='api'\n[tool.pytest.ini_options]\n",
        "backend/tests/test_api.py": "def test_a():\n    pass\n",
        "frontend/package.json": '{"scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "1"}}',
        "frontend/src/App.test.tsx": "test('x', () => {})\n",
        "frontend/node_modules/x/package.json": "{}",
    })
    files = await repo_files(work)
    assert not any("node_modules" in f for f in files)
    stacks = {(s.root, s.language, s.test_runner) for s in detect_stacks(work, files)}
    assert stacks == {("backend", "python", "pytest"), ("frontend", "node", "vitest")}


def test_ci_install_steps(tmp_path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: python -m pip install -e '.[dev]' && pytest\n"
        "      - run: pip install -r requirements-dev.txt\n"
        "      - run: pip install ${{ matrix.dep }}\n")
    assert ci_install_steps(tmp_path) == [["-e", ".[dev]"], ["-r", "requirements-dev.txt"]]


# ---- build gate -----------------------------------------------------------------------
BUILD_PY = (
    "import pathlib, sys\n"
    "root = pathlib.Path(__file__).parent\n"
    "(root / 'dist').mkdir(exist_ok=True)\n"
    "(root / 'dist' / 'bundle.js').write_text('built')\n"
    "if (root / 'src' / 'BROKEN.js').exists():\n"
    "    print('error: cannot resolve BROKEN.js', file=sys.stderr); sys.exit(1)\n"
)


def make_build_scout(root: str = "web"):
    from backend.models import ScoutResult, StackInfo, TestRun
    import sys
    st = StackInfo(root=root, language="node", build_cmd=[sys.executable, "build.py"])
    return ScoutResult(stacks=[st], install_ok=True, baseline=TestRun(exit_code=0))


async def test_build_gate_fails_verdict_when_build_breaks(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={"web/build.py": BUILD_PY,
                                                 "web/src/app.js": "export const a = 1\n"})
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    sc = make_build_scout()
    s = make_settings()
    (work / "web/src/app.js").write_text("export const a = 2\n", encoding="utf-8")
    ok = await verify(None, sc, gm, full=True, settings=s)
    assert ok.build_ok and ok.passed
    (work / "web/src/BROKEN.js").write_text("x\n", encoding="utf-8")
    bad = await verify(None, sc, gm, full=True, settings=s)
    assert not bad.build_ok and not bad.passed
    assert "build failed" in bad.reasons
    assert "--- build ---" in bad.error_excerpt and "cannot resolve" in bad.error_excerpt
    # the build output never shows up as a change to commit
    assert not any(f.startswith("web/dist") for f in await gm.changed_files(await gm.head()))


async def test_build_gate_skipped_when_stack_untouched(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={"web/build.py": BUILD_PY,
                                                 "web/src/BROKEN.js": "x\n",
                                                 "api/main.py": "x = 1\n"})
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    (work / "api/main.py").write_text("x = 2\n", encoding="utf-8")
    v = await verify(None, make_build_scout(), gm, full=True, settings=make_settings())
    assert v.build_ok


async def test_untested_frontend_with_build_script_is_a_stack(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={
        "frontend/package.json": '{"scripts": {"build": "vite build"}, "dependencies": {"react": "18"}}',
        "frontend/src/App.jsx": "export default () => null\n",
        "docs/package.json": '{"scripts": {"start": "serve"}}',
    })
    stacks = detect_stacks(work, await repo_files(work))
    found = {s.root: s for s in stacks}
    assert "frontend" in found and found["frontend"].test_cmd is None
    assert found["frontend"].build_cmd
    assert "docs" not in found
