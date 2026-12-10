"""Regression tests for defects found in the M3 adversarial review."""
from __future__ import annotations

import json
import sys
import time

import pytest

from backend.core import scout as scout_mod
from backend.core.git_manager import GitManager, is_protected_test_asset, is_test_file
from backend.core.scout import (_compose_ports, _dirty_paths, _keep_git_clean, _node_test_cmd,
                                _split_pytest_args, ci_install_steps, detect_stacks,
                                project_pytest_args, repo_files, symbol_map)
from backend.core.test_results import parse_jest_json, parse_junit, run_process, summary_counts
from backend.core.verifier import _assess_run, _stack_for, _vanished, plan_targets, verify
from backend.models import ScoutResult, StackInfo, Task, TestResult, TestRun
from tests.conftest import git, make_fixture_repo, make_settings


def _run(results=(), exit_code=0, coarse=False, counts=None, root="."):
    return TestRun(results=[TestResult(id=i, file=i.split("::")[0], name=i, outcome=o)
                            for i, o in results],
                   exit_code=exit_code, coarse=coarse, summary_counts=counts or {},
                   stack_root=root)


def _scout(baseline: TestRun, stacks=None, known=()):
    stacks = stacks or [StackInfo(root=".", language="python", test_runner="pytest",
                                  test_cmd=["pytest"])]
    return ScoutResult(stacks=stacks, install_ok=True, baseline=baseline,
                       baseline_runs={".": baseline}, known_failing=set(known))


PY = StackInfo(root=".", language="python", test_runner="pytest", test_cmd=["pytest"])


# ---- original-test protection ---------------------------------------------------------
async def test_renamed_original_test_is_detected(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={"tests/test_orders.py": "def test_a():\n    assert 1\n",
                                                 "app.py": "x = 1\n"})
    gm = GitManager(work, "origin", "main")
    base = await gm.setup()
    git(work, "mv", "tests/test_orders.py", "tests/test_orders_new.py")
    git(work, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qm", "rename")
    assert "tests/test_orders.py" in await gm.changed_files(base)
    assert await gm.touched_original_tests() == ["tests/test_orders.py"]


async def test_snapshot_and_fixture_data_are_protected(tmp_path):
    files = {"src/components/Button.test.tsx": "test('x', () => {})\n",
             "src/components/__snapshots__/Button.test.tsx.snap": "exports[`x`] = `a`;\n",
             "tests/fixtures/expected_report.txt": "total: 3\n",
             "src/setupTests.ts": "import '@testing-library/jest-dom'\n",
             "src/app.ts": "export const a = 1\n"}
    work, _ = make_fixture_repo(tmp_path, files=files)
    gm = GitManager(work, "origin", "main")
    await gm.setup()
    for f in ("src/components/__snapshots__/Button.test.tsx.snap",
              "tests/fixtures/expected_report.txt", "src/setupTests.ts"):
        assert gm.is_original_test(f), f
        (work / f).write_text("changed\n")
    assert not gm.is_original_test("src/app.ts")
    assert len(await gm.touched_original_tests()) == 3


def test_strict_test_file_predicate():
    assert is_test_file("tests/test_x.py") and is_test_file("src/a.spec.ts")
    assert not is_test_file("tests/fixtures/data.json")
    assert not is_test_file("tests/conftest.py")
    assert is_protected_test_asset("tests/conftest.py")


def test_fixture_data_file_is_not_a_test_target(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "data.json").write_text("{}")
    sc = _scout(_run())
    assert plan_targets(None, ["tests/data.json"], sc, tmp_path) == {}


# ---- verdict soundness ---------------------------------------------------------------
def test_targeted_coarse_failure_is_never_excused():
    base = _run(exit_code=1, coarse=True, counts={"failed": 1, "passed": 40})
    st = StackInfo(root=".", language="node", test_runner="npm", test_cmd=["npm", "test"])
    sc = _scout(base, [st])
    run = _run(exit_code=1, coarse=True, counts={"failed": 1, "passed": 2})
    assert _assess_run(run, st, ["src/a.test.js"], sc)


def test_coarse_full_run_with_lost_tests_fails():
    base = _run(exit_code=1, coarse=True, counts={"failed": 1, "passed": 40})
    st = StackInfo(root=".", language="node", test_runner="npm", test_cmd=["npm", "test"])
    sc = _scout(base, [st])
    assert _assess_run(_run(exit_code=1, coarse=True, counts={"failed": 1, "passed": 10}), st, None, sc)
    assert _assess_run(_run(exit_code=1, coarse=True, counts={}), st, None, sc)
    assert not _assess_run(_run(exit_code=1, coarse=True, counts={"failed": 1, "passed": 41}), st, None, sc)


def test_pytest_interrupted_with_known_failures_is_a_problem():
    base = _run([("t.py::known", "failed")], exit_code=1)
    sc = _scout(base, known={"t.py::known"})
    assert _assess_run(_run([("t.py::known", "failed")], exit_code=2), PY, None, sc)
    assert not _assess_run(_run([("t.py::known", "failed")], exit_code=1), PY, None, sc)


def test_no_tests_collected_from_targets_fails():
    sc = _scout(_run([("t.py::a", "passed")]))
    assert _assess_run(_run(exit_code=5), PY, ["tests/test_new.py"], sc)


def test_vanished_or_skipped_baseline_tests_are_regressions():
    base = _run([("t.py::a", "passed"), ("t.py::b", "passed"), ("u.py::c", "passed")])
    sc = _scout(base)
    now = _run([("t.py::a", "passed"), ("t.py::b", "skipped")])
    assert _vanished(now, PY, None, sc) == ["t.py::b", "u.py::c"]
    # targeted: only the targeted files are in scope
    assert _vanished(now, PY, ["t.py"], sc) == ["t.py::b"]


def test_js_target_goes_to_node_stack_when_roots_coincide():
    node = StackInfo(root=".", language="node", test_runner="jest", test_cmd=["jest"])
    assert _stack_for("src/cart.test.ts", [PY, node]) is node
    assert _stack_for("tests/test_x.py", [PY, node]) is PY
    assert _stack_for("src/cart.test.ts", [PY]) is None


async def test_order_dependent_regression_is_not_excused_as_flaky(tmp_path):
    """A failure that reproduces on an identical re-run stays a regression; a genuinely
    intermittent one (fails once, then passes) is excused."""
    files = {"pyproject.toml": "[tool.pytest.ini_options]\ntestpaths=['tests']\n",
             "app.py": "STATE = []\n",
             "tests/test_a.py": "import app\n\ndef test_a():\n    app.STATE.append(1)\n",
             "tests/test_b.py": "import app, os, pathlib\n\n"
                                "def test_b():\n    assert not app.STATE\n"}
    work, _ = make_fixture_repo(tmp_path, files=files)
    s = make_settings(TEST_TIMEOUT_SEC=120)
    gm = GitManager(work, "origin", "main")
    base = await gm.setup()
    st = StackInfo(root=".", language="python", test_runner="pytest", python=sys.executable,
                   test_cmd=[sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
                             "--junitxml={RESULT_FILE}", "-o", "junit_family=xunit1"])
    # Baseline: test_b passes because test_a does not touch STATE yet.
    (work / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    git(work, "-c", "user.name=a", "-c", "user.email=a@b", "commit", "-qam", "base")
    base = await gm.head()
    from backend.core.test_results import run_tests
    baseline = await run_tests(st, targets=None, timeout_s=120, repo=work)
    assert baseline.passed_ids == {"tests/test_a.py::test_a", "tests/test_b.py::test_b"}
    sc = ScoutResult(stacks=[st], install_ok=True, baseline=baseline,
                     baseline_runs={".": baseline})
    gm._original.discard("tests/test_a.py")  # let the "change" edit it for this scenario
    (work / "tests" / "test_a.py").write_text("import app\n\ndef test_a():\n    app.STATE.append(1)\n")
    v = await verify(Task(id="T", title="t", description="d", target_files=[], test_targets=[],
                          base_sha=base), sc, gm, full=True, settings=s)
    assert not v.passed and v.regressions == ["tests/test_b.py::test_b"] and not v.flaky

    # Intermittent: fails on the first run only.
    flag = work / "flag.txt"
    (work / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    (work / "tests" / "test_b.py").write_text(
        "import pathlib\n\ndef test_b():\n    p = pathlib.Path(r'%s')\n"
        "    first = not p.exists()\n    p.write_text('x')\n    assert not first\n" % flag)
    gm._original.discard("tests/test_b.py")
    v = await verify(Task(id="T", title="t", description="d", target_files=[], test_targets=[],
                          base_sha=base), sc, gm, full=True, settings=s)
    assert v.passed and v.flaky == ["tests/test_b.py::test_b"]


# ---- parsers --------------------------------------------------------------------------
def test_inherited_pytest_tests_get_distinct_ids(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "base.py").write_text("")
    (tmp_path / "tests" / "test_a.py").write_text("")
    (tmp_path / "tests" / "test_b.py").write_text("")
    xml = tmp_path / "r.xml"
    xml.write_text("""<testsuites><testsuite>
 <testcase classname="tests.test_a.TestA" name="test_inherited" file="tests/base.py"><failure message="x"/></testcase>
 <testcase classname="tests.test_b.TestB" name="test_inherited" file="tests/base.py"/>
</testsuite></testsuites>""")
    res = {r.id: r.outcome for r in parse_junit(xml, root_dir=tmp_path)}
    assert res == {"tests/test_a.py::TestA::test_inherited": "failed",
                   "tests/test_b.py::TestB::test_inherited": "passed"}


def test_duplicate_jest_titles_get_distinct_ids(tmp_path):
    data = {"testResults": [{"name": str(tmp_path / "a.test.js"), "assertionResults": [
        {"fullName": "x works", "status": "failed"}, {"fullName": "x works", "status": "passed"}]}]}
    p = tmp_path / "r.json"
    p.write_text(json.dumps(data))
    ids = [r.id for r in parse_jest_json(p, root_dir=tmp_path)]
    assert ids == ["a.test.js::x works", "a.test.js::x works #2"]


def test_mocha_and_tap_summaries():
    assert summary_counts("  12 passing (40ms)\n  1 failing\n") == {"passed": 12, "failed": 1}
    assert summary_counts("# tests 3\n# pass 2\n# fail 1\n") == {"passed": 2, "failed": 1}


async def test_background_child_holding_stdout_is_no_false_timeout(tmp_path):
    pid_file = tmp_path / "pid"
    code = ("import subprocess, sys, pathlib\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"pathlib.Path(r'{pid_file}').write_text(str(p.pid))\n"
            "print('main done')\n")
    t0 = time.monotonic()
    rc, out, timed_out, _ = await run_process([sys.executable, "-c", code], tmp_path, 30)
    assert rc == 0 and not timed_out and "main done" in out
    assert time.monotonic() - t0 < 20
    from tests.test_opencode_runner import _pid_alive
    child = int(pid_file.read_text())
    for _ in range(50):
        if not _pid_alive(child):
            break
        time.sleep(0.1)
    assert not _pid_alive(child), "orphaned child was not killed"


# ---- scout --------------------------------------------------------------------------
def test_ci_steps_skip_tooling_and_install_local_paths_editable(tmp_path):
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("steps:\n  - run: pip install --upgrade pip\n"
                               "  - run: pip install tox pytest\n"
                               "  - run: pip install .[test]\n")
    assert ci_install_steps(tmp_path) == [["-e", ".[test]"]]


def test_node_script_arguments_are_kept():
    cmd, env = _node_test_cmd("cross-env TZ=UTC jest -c jest.unit.config.js --watch", "jest")
    assert cmd[0] == "{NODE_BIN:jest}" and cmd[1:3] == ["-c", "jest.unit.config.js"]
    assert "--watch" not in cmd and "--json" in cmd and env == {"TZ": "UTC"}
    cmd, _ = _node_test_cmd("vitest --config vitest.unit.ts", "vitest")
    assert cmd[1:4] == ["run", "--config", "vitest.unit.ts"]
    cmd, _ = _node_test_cmd("npm run build && jest", "jest")
    assert cmd[1:3] == ["test", "--"]


async def test_nested_requirements_are_carried_to_parent(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={
        "setup.cfg": "[flake8]\nmax-line-length=100\n",
        "backend/requirements.txt": "requests\n",
        "backend/tests/test_api.py": "def test_a():\n    pass\n"})
    stacks = detect_stacks(work, await repo_files(work))
    assert [(s.root, s.requirements) for s in stacks] == [(".", ["backend/requirements.txt"])]


def test_project_pytest_args_from_makefile(tmp_path):
    (tmp_path / "tests" / "unit").mkdir(parents=True)
    (tmp_path / "Makefile").write_text("test:\n\tpytest tests/unit -m 'not slow' --cov=app -x\n")
    source, args = project_pytest_args(tmp_path, ".")
    assert source == "Makefile"
    opts, paths = _split_pytest_args(args, tmp_path)
    assert paths == ["tests/unit"] and opts == ["-m", "not slow"]


async def test_install_artifacts_never_dirty_git(tmp_path):
    work, _ = make_fixture_repo(tmp_path, files={"package-lock.json": "{}\n", "a.py": "x=1\n",
                                                 "mine.py": "y=1\n"})
    (work / "mine.py").write_text("y=2\n")  # the user's own uncommitted change
    before = await _dirty_paths(work)
    (work / "package-lock.json").write_text('{"changed": true}\n')
    (work / "calc.egg-info").mkdir()
    (work / "calc.egg-info" / "PKG-INFO").write_text("x")
    await _keep_git_clean(work, before, lambda m: None)
    assert (work / "package-lock.json").read_text() == "{}\n"
    assert (work / "mine.py").read_text() == "y=2\n"
    assert git(work, "status", "--porcelain") == "M mine.py"


async def test_failing_typecheck_is_dropped_at_baseline(tmp_path):
    st = StackInfo(root=".", language="python", test_runner="pytest",
                   typecheck_cmd=[sys.executable, "-c", "import sys; sys.exit(1)"],
                   typecheck_takes_files=True)
    await scout_mod._check_static_tools(tmp_path, st, make_settings())
    assert st.typecheck_cmd is None


def test_symbol_map_survives_pathological_files(tmp_path):
    (tmp_path / "gen.py").write_text("x = " + "(" * 5000 + "1" + ")" * 5000 + "\n")
    (tmp_path / "ok.py").write_text("def hello(a):\n    pass\n")
    out = symbol_map(tmp_path, ["gen.py", "ok.py"], 500)
    assert "def hello(a)" in out


def test_compose_ports():
    text = 'services:\n  db:\n    ports:\n      - "5432:5432"\n      - 127.0.0.1:6379:6379\n'
    assert _compose_ports(text) == [5432, 6379]
