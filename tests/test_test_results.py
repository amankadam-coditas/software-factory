from __future__ import annotations

import json
from pathlib import Path

from backend.core.test_results import (build_command, merge_runs, parse_jest_json, parse_junit,
                                       summary_counts)
from backend.models import RESULT_FILE, StackInfo, TestResult, TestRun

JUNIT_XUNIT1 = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="1" failures="1" skipped="1" tests="5">
 <testcase classname="tests.test_ops" name="test_add" file="tests/test_ops.py" line="3" time="0.001"/>
 <testcase classname="tests.test_ops.TestCalc" name="test_mul" file="tests/test_ops.py" line="9" time="0.002">
  <failure message="assert 6 == 7">def test_mul():
&gt;   assert 6 == 7
E   assert 6 == 7
tests/test_ops.py:10: AssertionError</failure>
 </testcase>
 <testcase classname="tests.test_ops" name="test_param[1-2]" file="tests/test_ops.py" time="0"/>
 <testcase classname="tests.test_db" name="test_conn" file="tests/test_db.py" time="0">
  <error message="ConnectionRefusedError: [Errno 111] Connection refused">trace</error>
 </testcase>
 <testcase classname="tests.test_ops" name="test_skip" file="tests/test_ops.py" time="0">
  <skipped message="later"/>
 </testcase>
</testsuite></testsuites>"""

JUNIT_XUNIT2 = """<testsuites><testsuite>
 <testcase classname="tests.test_ops.TestCalc" name="test_mul" time="0.1"/>
 <testcase classname="pkg.tests.test_x" name="test_y" time="0.1"/>
</testsuite></testsuites>"""


def test_parse_junit_xunit1(tmp_path):
    p = tmp_path / "r.xml"
    p.write_text(JUNIT_XUNIT1)
    res = {r.id: r for r in parse_junit(p)}
    assert res["tests/test_ops.py::test_add"].outcome == "passed"
    mul = res["tests/test_ops.py::TestCalc::test_mul"]
    assert mul.outcome == "failed" and "assert 6 == 7" in mul.message
    assert res["tests/test_ops.py::test_param[1-2]"].outcome == "passed"
    assert res["tests/test_db.py::test_conn"].outcome == "error"
    assert res["tests/test_ops.py::test_skip"].outcome == "skipped"


def test_parse_junit_prefixes_stack_root(tmp_path):
    p = tmp_path / "r.xml"
    p.write_text(JUNIT_XUNIT1)
    ids = {r.id for r in parse_junit(p, root="backend")}
    assert "backend/tests/test_ops.py::test_add" in ids


def test_parse_junit_xunit2_guesses_paths(tmp_path):
    p = tmp_path / "r.xml"
    p.write_text(JUNIT_XUNIT2)
    ids = {r.id for r in parse_junit(p)}
    assert ids == {"tests/test_ops.py::TestCalc::test_mul", "pkg/tests/test_x.py::test_y"}


def test_parse_jest_and_vitest_json(tmp_path):
    root = tmp_path / "web"
    (root / "src").mkdir(parents=True)
    data = {"numFailedTests": 1, "testResults": [
        {"name": str(root / "src" / "math.test.js"), "status": "failed", "assertionResults": [
            {"ancestorTitles": ["math"], "title": "adds", "fullName": "math adds",
             "status": "passed", "failureMessages": [], "duration": 3},
            {"ancestorTitles": ["math"], "title": "divides", "fullName": "math divides",
             "status": "failed", "failureMessages": ["AssertionError: expected 1 to be 2"]},
            {"ancestorTitles": [], "title": "todo one", "status": "todo"},
        ]},
        {"name": str(root / "src" / "broken.test.js"), "status": "failed",
         "message": "SyntaxError: Unexpected token", "assertionResults": []},
    ]}
    p = tmp_path / "r.json"
    p.write_text(json.dumps(data))
    res = {r.id: r for r in parse_jest_json(p, root_dir=root, root="web")}
    assert res["web/src/math.test.js::math adds"].outcome == "passed"
    div = res["web/src/math.test.js::math divides"]
    assert div.outcome == "failed" and "expected 1 to be 2" in div.message
    assert res["web/src/math.test.js::todo one"].outcome == "skipped"
    assert res["web/src/broken.test.js::<suite>"].outcome == "error"


def test_summary_counts():
    assert summary_counts("===== 1 failed, 12 passed, 2 errors in 0.3s =====") == \
        {"failed": 1, "passed": 12, "error": 2}
    assert summary_counts("Tests:       2 failed, 5 passed, 7 total")["failed"] == 2
    assert summary_counts(" Tests  1 failed | 3 passed (4)") == {"failed": 1, "passed": 3}


def test_build_command_targets_per_runner():
    rf = Path("out.xml")
    py = StackInfo(root="api", language="python", test_runner="pytest",
                   test_cmd=["py", "-m", "pytest", f"--junitxml={RESULT_FILE}"])
    assert build_command(py, ["api/tests/test_a.py::test_x"], rf) == \
        ["py", "-m", "pytest", "--junitxml=out.xml", "tests/test_a.py::test_x"]
    vt = StackInfo(root=".", language="node", test_runner="vitest", test_cmd=["vitest", "run"])
    assert build_command(vt, ["src/a.test.ts::suite x", "src/a.test.ts"], rf) == \
        ["vitest", "run", "src/a.test.ts"]
    jest = StackInfo(root=".", language="node", test_runner="jest", test_cmd=["jest"])
    assert build_command(jest, ["src/a.test.ts"], rf) == ["jest", "--runTestsByPath", "src/a.test.ts"]


def test_merge_runs_keeps_worst_exit_code():
    a = TestRun(exit_code=0, results=[TestResult(id="a::x", name="x", outcome="passed")])
    b = TestRun(exit_code=1, results=[TestResult(id="b::y", name="y", outcome="failed")])
    m = merge_runs([a, b])
    assert m.exit_code == 1 and m.passed_ids == {"a::x"} and m.failed_ids == {"b::y"}
