"""M6: standards pack and checks, telemetry outbox, escalations, QA stage and final gate."""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from backend.adapters import skills
from backend.adapters.skills import CompiledStandards, StandardsRule, load_standards, rules_for
from backend.adapters.telemetry import TelemetryReporter
from backend.core import qa_agent
from backend.core.qa_agent import run_qa as real_run_qa
from backend.core.escalation import EscalationManager
from backend.core.gate import final_gate, parse_review, scan_added
from backend.core.git_manager import GitManager
from backend.models import RunState, TelemetrySnapshot
from backend.state_store import StateStore
from tests.conftest import ROOT, git, make_settings
from tests.test_m4_loop import harness, ops_with, make_test, quick_scout, remote_log  # noqa: F401


def diff_of(path: str, lines: list[str]) -> str:
    body = "".join(f"+{ln}\n" for ln in lines)
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n+++ b/{path}\n"
            f"@@ -0,0 +1,{len(lines)} @@\n{body}")


# ---- standards pack ------------------------------------------------------------------
def test_sample_pack_compiles_to_rules_and_dependencies():
    std = load_standards(ROOT / "skills" / "_sample_pack")
    areas = {r.area for r in std.rules}
    assert {"auth", "ui", "brand", "testing"} <= areas
    assert any("require_user" in r.text for r in std.rules)
    assert {d.name for d in std.dependencies} == {"@acme/ui", "httpx"}
    assert next(d for d in std.dependencies if d.name == "@acme/ui").manager == "npm"
    assert std.summary and len(std.summary) <= 1600


def test_yaml_rules_win_and_rules_for_filters_by_glob(tmp_path):
    (tmp_path / "forgeline_rules.yaml").write_text(
        "rules:\n  - {id: auth-01, area: auth, text: Use the auth layer., applies_to: ['api/**']}\n"
        "  - {id: ui-01, area: ui, text: Use the library., applies_to: ['web/*.tsx']}\n",
        encoding="utf-8")
    (tmp_path / "other.md").write_text("- Must ignore me\n", encoding="utf-8")
    std = load_standards(tmp_path)
    assert [r.id for r in std.rules] == ["auth-01", "ui-01"]
    assert [r.id for r in rules_for(["api/users.py"], std)] == ["auth-01"]
    assert [r.id for r in rules_for(["web/App.tsx"], std)] == ["ui-01"]
    assert rules_for(["README.md"], std) == []
    assert load_standards(tmp_path / "missing") == CompiledStandards()


def test_auth_check_fires_and_stays_silent(tmp_path):
    s = make_settings(AUTH_DEPENDENCY_NAME="require_user")
    bad = diff_of("app/api.py", ['@router.get("/x")', "async def x():", "    return 1"])
    good = diff_of("app/api.py", ['@router.get("/x")',
                                  "async def x(user=Depends(require_user)):", "    return 1"])
    assert [f.rule_id for f in skills.run_checks(bad, tmp_path, s)] == ["auth-dependency"]
    assert skills.run_checks(good, tmp_path, s) == []
    assert skills.run_checks(bad, tmp_path, make_settings()) == []        # disabled when unset


def test_ui_check_fires_and_stays_silent(tmp_path):
    s = make_settings(UI_LIBRARY_IMPORT="@acme/ui")
    bad = diff_of("web/A.tsx", ["export const A = () => <button>go</button>;"])
    good = diff_of("web/A.tsx", ["export const A = () => <Button>go</Button>;"])
    assert [f.rule_id for f in skills.run_checks(bad, tmp_path, s)] == ["ui-library"]
    assert skills.run_checks(good, tmp_path, s) == []


def test_brand_check_fires_and_stays_silent(tmp_path):
    s = make_settings(BRAND_TOKENS_ONLY=True)
    bad = diff_of("web/a.css", [".a { color: #ff0000; }"])
    good = diff_of("web/a.css", [".a { color: var(--brand-red); }", "#main { margin: 0; }"])
    assert [f.rule_id for f in skills.run_checks(bad, tmp_path, s)] == ["brand-tokens"]
    assert skills.run_checks(good, tmp_path, s) == []


# ---- escalation -----------------------------------------------------------------------
def _mgr(tmp_path, **kw):
    store = StateStore(tmp_path)
    st = RunState(run_id="r", repo=str(tmp_path), feature="f",
                  dark_mode=kw.get("DARK_FACTORY_MODE", True))
    return EscalationManager(make_settings(**kw), store, tmp_path, get_state=lambda: st), st, store


async def test_dark_mode_never_waits(tmp_path):
    m, st, _ = _mgr(tmp_path, DARK_FACTORY_MODE=True)
    r = await asyncio.wait_for(m.raise_("Q?", "default", {}), 1)
    assert r.auto_resolved and r.response == "default"
    assert st.auto_resolved_escalations == 1 and st.human_interventions == 0
    assert "[AUTO-RESOLVED]" in (tmp_path / "ASSUMPTIONS.md").read_text(encoding="utf-8")


async def test_timeout_resolves_to_default(tmp_path):
    m, st, store = _mgr(tmp_path, DARK_FACTORY_MODE=False, ESCALATION_TIMEOUT_SEC=0)
    r = await m.raise_("Q?", "fallback", {})
    assert r.auto_resolved and st.human_interventions == 0
    assert "escalation_requested" in [e.type for e in store.recent()]


async def test_answer_counts_as_human_intervention(tmp_path):
    m, st, store = _mgr(tmp_path, DARK_FACTORY_MODE=False, ESCALATION_TIMEOUT_SEC=30)
    task = asyncio.create_task(m.raise_("Q?", "fallback", {"k": 1}))
    await asyncio.sleep(0.05)
    esc = m.pending()[0]
    m.answer(esc.id, "use B")
    r = await asyncio.wait_for(task, 2)
    assert r.response == "use B" and not r.auto_resolved
    assert st.human_interventions == 1 and st.auto_resolved_escalations == 0
    assert [h["kind"] for h in st.human_inputs] == ["escalation_answer"]
    assert "human_input" in [e.type for e in store.recent()]
    with pytest.raises(KeyError):
        m.answer(esc.id, "again")


# ---- telemetry --------------------------------------------------------------------------
class Receiver:
    def __init__(self) -> None:
        self.status = 200
        self.bodies: list[dict] = []
        self.auth: list[str | None] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):          # noqa: N802
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n))
                outer.auth.append(self.headers.get("Authorization"))
                if outer.status < 300:
                    outer.bodies.append(body)
                self.send_response(outer.status)
                self.end_headers()

            def log_message(self, *a):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}/t"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def receiver():
    r = Receiver()
    yield r
    r.close()


def _reporter(tmp_path, url, **kw):
    st = RunState(run_id="run-1", repo=str(tmp_path), feature="f", commits=["abc"],
                  human_interventions=2)
    store = StateStore(tmp_path)
    rep = TelemetryReporter(make_settings(TELEMETRY_URL=url, TELEMETRY_API_KEY="k", **kw), tmp_path,
                            store, None, lambda: st, debounce_s=0.02)
    return rep, st, store


async def test_payload_has_every_snapshot_field_and_bearer_key(tmp_path, receiver):
    rep, _st, _ = _reporter(tmp_path, receiver.url)
    assert await rep.send("commit")
    body = receiver.bodies[0]
    assert set(TelemetrySnapshot.model_fields) <= set(body)
    assert body["run_id"] == "run-1" and body["human_interventions"] == 2
    assert receiver.auth == ["Bearer k"]


def _status_state(tmp_path):
    from backend.models import Task
    tasks = [Task(id=f"T-0{i}", title=f"task {i}", description="d", target_files=[],
                  test_targets=[], status="DONE" if i < 3 else "PENDING") for i in range(1, 8)]
    tasks[2].title, tasks[2].status = "cleaning costs", "RUNNING"
    return RunState(run_id="run-1", repo=str(tmp_path), feature="f", stage="VERIFY",
                    tasks=tasks, current_task_id="T-03", commits=["a"] * 23,
                    tests_current_passed=14, tests_current_failed=2)


async def test_status_text_matches_the_event_shape(tmp_path, receiver):
    st = _status_state(tmp_path)
    rep = TelemetryReporter(make_settings(TELEMETRY_URL=receiver.url, TEAM_NAME="agent-grid",
                                          TELEMETRY_FORMAT="both"), tmp_path, None, None,
                            lambda: st)
    assert await rep.send("x")
    text = receiver.bodies[0]["status_text"].splitlines()
    assert text[0].startswith("# status \u00b7 team agent-grid \u00b7 ")
    assert text[1:] == ["task:      3 of 7 \u00b7 cleaning costs", "station:   test",
                        "tests:     14 of 16 passing", "commits:   23 so far",
                        "cost:      $0.00 so far", "stuck on:  nothing"]
    assert (tmp_path / "STATUS.md").read_text(encoding="utf-8").startswith("# status")


async def test_field_map_selects_renames_and_adds_static_fields(tmp_path, receiver):
    st = _status_state(tmp_path)
    s = make_settings(TELEMETRY_URL=receiver.url, TEAM_NAME="t1",
                      TELEMETRY_FIELD_MAP={"team": "team_id", "station": "stage",
                                           "commits_count": "commits"},
                      TELEMETRY_STATIC_FIELDS={"event": "buildathon"})
    rep = TelemetryReporter(s, tmp_path, None, None, lambda: st)
    assert await rep.send("x")
    assert receiver.bodies[0] == {"team_id": "t1", "stage": "test", "commits": 23,
                                  "event": "buildathon"}


def test_stuck_on_prefers_waiting_then_retries_then_gaps(tmp_path):
    from backend.adapters.telemetry import stuck_on
    st = _status_state(tmp_path)
    assert stuck_on(st) == "nothing"
    st.known_gaps = [{"id": "t::a", "reason": "x"}]
    assert "spec test" in stuck_on(st)
    st.tasks[2].retries, st.tasks[2].notes = 1, ["typecheck failed"]
    assert stuck_on(st).startswith("T-03 on fix retry 1: typecheck failed")
    st.stage = "WAITING_FOR_HUMAN"
    assert stuck_on(st) == "waiting for a human answer"


async def test_status_text_format_posts_plain_text(tmp_path):
    import httpx
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["ct"], seen["body"] = req.headers["content-type"], req.content.decode()
        return httpx.Response(200)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    st = _status_state(tmp_path)
    rep = TelemetryReporter(make_settings(TELEMETRY_URL="http://t.test/s",
                                          TELEMETRY_FORMAT="status_text"), tmp_path, None, None,
                            lambda: st, client=client)
    assert await rep.send("x")
    assert seen["ct"].startswith("text/plain") and "stuck on:  nothing" in seen["body"]
    await client.aclose()


async def test_failing_endpoint_fills_outbox_and_later_success_drains_it(tmp_path, receiver):
    rep, _st, store = _reporter(tmp_path, receiver.url)
    receiver.status = 503
    assert not await rep.send("a")
    assert not await rep.send("b")
    assert rep.outbox_size() == 2
    receiver.status = 200
    assert await rep.send("c")
    assert rep.outbox_size() == 0 and len(receiver.bodies) == 3
    sent = [e.data for e in store.recent() if e.type == "telemetry_sent"]
    assert [d["ok"] for d in sent] == [False, False, True, True, True]


async def test_exceptions_are_swallowed(tmp_path):
    rep, _st, _ = _reporter(tmp_path, "http://127.0.0.1:1/unreachable")
    assert await rep.send("x") is False
    assert rep.outbox_size() == 1
    rep2, _s, _ = _reporter(tmp_path / "sub", "not a url")
    assert await rep2.send("x") is False


async def test_trigger_events_send_one_post_per_burst(tmp_path, receiver):
    rep, _st, store = _reporter(tmp_path, receiver.url)
    task = asyncio.create_task(rep.run_triggers())
    await asyncio.sleep(0.05)
    for t in ("stage_changed", "commit", "push", "llm_call"):
        await store.event(t)
    await asyncio.sleep(0.6)
    await store.event("cr_received")
    await asyncio.sleep(0.6)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(receiver.bodies) == 2


# ---- gate pieces ------------------------------------------------------------------------
def test_scan_flags_debug_secret_focus_and_todo_but_not_tests_or_context():
    d = diff_of("web/a.ts", ["console.log('x');", "// TODO: fix", "const api_key = 'abcdEFGH12345678xyz';"])
    d += diff_of("tests/a.test.ts", ["it.only('x', () => {});", "console.log('ok in tests');"])
    d += diff_of("svc/a.py", ["print('x')", "breakpoint()"])
    found = {(f.file, f.rule_id, f.severity) for f in scan_added(d)}
    assert ("web/a.ts", "debug-statement", "WARNING") in found
    assert ("web/a.ts", "todo-marker", "WARNING") in found
    assert ("web/a.ts", "secret", "BLOCKER") in found
    assert ("tests/a.test.ts", "focused-test", "BLOCKER") in found
    assert not any(f[0] == "tests/a.test.ts" and f[1] == "debug-statement" for f in found)
    assert ("svc/a.py", "debug-statement", "BLOCKER") in found


def test_review_blocker_needs_a_listed_rule():
    out = parse_review('ok [{"rule_id":"auth-01","file":"a.py","line":3,"severity":"BLOCKER","message":"m"},'
                       '{"rule_id":"nope","file":"a.py","line":4,"severity":"BLOCKER","message":"n"}]',
                       {"auth-01"})
    assert [f.severity for f in out] == ["BLOCKER", "WARNING"]
    assert parse_review("no json here", {"x"}) is None


async def _prepared(h, change: bool = True):
    git_ = GitManager(h.work, "origin", "main", emit=None)
    await git_.setup()
    scout = await quick_scout(h.work, git_, h.settings, None)
    st = RunState(run_id="r", repo=str(h.work), feature="Add `multiply(a, b)` to calc/ops.py",
                  base_commit_sha=git_.base_commit_sha)
    if change:
        (h.work / "calc" / "ops.py").write_text(ops_with("multiply"), encoding="utf-8")
        (h.work / "tests" / "test_multiply.py").write_text(make_test("multiply"), encoding="utf-8")
        await git_.commit("feat(T-01): multiply")
        await git_.push()
        st.commits.append(await git_.head())
    return git_, scout, st


async def test_gate_reports_missing_token_and_flags_console_log_without_fixing_warnings(harness):
    h = harness
    git_, scout, st = await _prepared(h)
    f = h.work / ".factory"
    f.mkdir(exist_ok=True)
    (f / "CONTRACT_TOKENS.json").write_text(json.dumps([
        {"token": "multiply(a, b)", "kind": "code"}, {"token": "divide(a, b)", "kind": "code"}]))
    (h.work / "web.js").write_text("console.log('hi');\n", encoding="utf-8")
    await git_.commit("feat: web")
    await git_.push()
    fixes = []

    async def run_fix(task):
        fixes.append(task)
        return False
    rep = await final_gate(st, git=git_, settings=h.settings, scout=scout,
                           standards=CompiledStandards(), run_fix=run_fix)
    assert rep.contracts_missing == ["divide(a, b)"] and "multiply(a, b)" in rep.contracts_present
    assert [t.contract_tokens for t in fixes] == [["divide(a, b)"]]     # one targeted fix, for the token
    assert any(x["rule_id"] == "debug-statement" and x["severity"] == "WARNING" for x in rep.findings)
    assert len(fixes) == 1                                                # warnings did not trigger one
    assert rep.suite_ok and rep.pushed
    report = json.loads((f / "COMPLIANCE_REPORT.json").read_text(encoding="utf-8"))
    assert report["contracts_missing"] == ["divide(a, b)"] and report["head"]


# ---- QA ----------------------------------------------------------------------------------
def test_drop_tests_python_and_js(tmp_path):
    py = tmp_path / "t.py"
    py.write_text("def test_a():\n    assert 1\n\n\n@mark\ndef test_b():\n    assert 0\n\n\n"
                  "class TestC:\n    def test_c(self):\n        assert 0\n", encoding="utf-8")
    assert qa_agent.drop_tests(py, ["t.py::test_b", "t.py::TestC::test_c"]) is False
    left = py.read_text(encoding="utf-8")
    assert "test_a" in left and "test_b" not in left and "TestC" not in left
    assert qa_agent.drop_tests(py, ["t.py::test_a"]) is True and not py.exists()
    js = tmp_path / "a.forgeline.test.js"
    js.write_text("describe('s', () => {\n  it('keeps', () => { expect(1).toBe(1); });\n"
                  "  it('drops (x)', () => {\n    expect(')').toBe(2);\n  });\n});\n", encoding="utf-8")
    assert qa_agent.drop_tests(js, ["s drops (x)"]) is False
    text = js.read_text(encoding="utf-8")
    assert "keeps" in text and "drops" not in text


async def test_qa_commits_passing_tests_registers_them_and_removes_failing_ones(harness):
    h = harness
    git_, scout, st = await _prepared(h)
    slug = qa_agent.slugify(st.feature)
    path = f"tests/test_forgeline_{slug}.py"
    good = "from calc.ops import multiply\n\n\ndef test_qa_multiply():\n    assert multiply(3, 4) == 12\n"
    bad = "\n\ndef test_qa_contradicts_spec():\n    from calc.ops import multiply\n    assert multiply(3, 4) == 13\n"
    h.set_script([{"writes": {path: good + bad}, "text": "wrote"},       # author
                  {"text": '{"test_wrong": [], "code_wrong": ["x"]}'},   # triage: code is wrong
                  {"text": "could not fix"}])                            # builder fix: no change
    before = len(remote_log(h.bare))
    rep = await real_run_qa(st, git=git_, settings=h.settings, scout=scout)
    assert rep.committed_sha and rep.pushed and rep.files == [path]
    assert [d["id"] for d in rep.tests_dropped] == [f"{path}::test_qa_contradicts_spec"]
    assert any("test_qa_multiply" in t for t in rep.tests_kept)
    src = (h.work / path).read_text(encoding="utf-8")
    assert "test_qa_multiply" in src and "contradicts" not in src
    assert path in git_.factory_tests and not git_.is_original_test(path)
    assert len(remote_log(h.bare)) == before + 1
    assert remote_log(h.bare)[0].startswith("test(factory):")
    assert json.loads((h.work / ".factory" / "QA_REPORT.json").read_text())["committed_sha"] == rep.committed_sha
    assert st.qa_tests_added == 1 and git(h.work, "status", "--porcelain") == ""


async def test_qa_with_only_failing_tests_commits_nothing(harness):
    h = harness
    git_, scout, st = await _prepared(h)
    path = f"tests/test_forgeline_{qa_agent.slugify(st.feature)}.py"
    bad = "from calc.ops import multiply\n\n\ndef test_wrong():\n    assert multiply(3, 4) == 13\n"
    h.set_script([{"writes": {path: bad}}, {"text": "{}"}, {"text": "no change"}])
    head = await git_.head()
    rep = await real_run_qa(st, git=git_, settings=h.settings, scout=scout)
    assert rep.committed_sha is None and rep.skipped_reason == "every QA test was dropped"
    assert await git_.head() == head and not (h.work / path).exists()
    assert not git_.factory_tests


async def test_qa_reverts_files_outside_its_allowed_names(harness):
    h = harness
    git_, scout, st = await _prepared(h)
    path = f"tests/test_forgeline_{qa_agent.slugify(st.feature)}.py"
    good = "from calc.ops import multiply\n\n\ndef test_ok():\n    assert multiply(2, 2) == 4\n"
    h.set_script([{"writes": {path: good, "calc/ops.py": "broken(", "tests/test_add_more.py": "x"}}])
    rep = await real_run_qa(st, git=git_, settings=h.settings, scout=scout)
    assert rep.committed_sha and (h.work / "calc" / "ops.py").read_text(encoding="utf-8") == ops_with("multiply")
    assert not (h.work / "tests" / "test_add_more.py").exists()
    assert any("reverted" in n for n in rep.notes)


async def test_qa_fix_round_fixes_code_and_ships_tests_and_fix(harness):
    h = harness
    git_, scout, st = await _prepared(h)
    path = f"tests/test_forgeline_{qa_agent.slugify(st.feature)}.py"
    tests = ("from calc.ops import multiply\n\n\ndef test_ok():\n    assert multiply(2, 2) == 4\n\n\n"
             "def test_power():\n    from calc.ops import power\n    assert power(2, 3) == 8\n")
    h.set_script([{"writes": {path: tests}},                                  # author
                  {"text": '{"test_wrong": [], "code_wrong": ["test_power"]}'},  # triage
                  {"writes": {"calc/ops.py": ops_with("multiply", "power")}}])   # fix round 1
    rep = await real_run_qa(st, git=git_, settings=h.settings, scout=scout)
    assert rep.committed_sha and rep.builder_fix == "shipped"
    assert not rep.tests_dropped and not rep.known_gaps and not st.known_gaps
    # fix and tests are separate commits, fix first; the fix commit holds no test file
    assert rep.fix_commit_sha and remote_log(h.bare)[:2] == [
        "test(factory): independent QA tests for add multiply a b to calc ops py",
        "fix(QA-FIX): fix defects found by the independent QA tests"]
    assert git(h.work, "show", "--name-only", "--format=", rep.fix_commit_sha).split() == ["calc/ops.py"]
    assert "def power" in (h.work / "calc" / "ops.py").read_text(encoding="utf-8")
    assert git(h.work, "status", "--porcelain") == ""


async def test_qa_fix_round_that_breaks_a_test_is_rolled_back_and_gap_recorded(harness):
    h = harness
    git_, scout, st = await _prepared(h)
    path = f"tests/test_forgeline_{qa_agent.slugify(st.feature)}.py"
    tests = ("from calc.ops import multiply\n\n\ndef test_ok():\n    assert multiply(2, 2) == 4\n\n\n"
             "def test_power():\n    from calc.ops import power\n    assert power(2, 3) == 8\n")
    broken = ops_with("power").replace("def add", "def add_removed")   # fixes power, breaks add
    h.set_script([{"writes": {path: tests}},
                  {"text": '{"test_wrong": []}'},
                  {"writes": {"calc/ops.py": broken}}])
    rep = await real_run_qa(st, git=git_, settings=h.settings, scout=scout)
    assert rep.committed_sha and rep.builder_fix == "not needed"
    assert any("rolled back" in n for n in rep.notes)
    assert [g["id"] for g in rep.known_gaps] == [f"{path}::test_power"]
    assert st.known_gaps == rep.known_gaps
    assert (h.work / "calc" / "ops.py").read_text(encoding="utf-8") == ops_with("multiply")


# ---- pack-driven checks -------------------------------------------------------------------
PACK_MD = '''# Potato login

- Every new route must be wrapped in `PotatoGuard`.

```forgeline-checks
- id: potato-login
  kind: require_pattern
  area: auth
  files: "frontend/src/**/*.{tsx,jsx}"
  when: "<Route\\\\b"
  pattern: "PotatoGuard"
  message: "New routes must be wrapped in PotatoGuard"
- id: sunset-ui
  kind: forbid_pattern
  files: "**/*.{tsx,jsx}"
  pattern: "<(button|input)\\\\b"
  message: "Use Sunset UI components"
- id: no-axios
  kind: forbid_import
  files: "**/*.ts"
  pattern: axios
- id: broken
  kind: forbid_pattern
  pattern: "("
```
'''


def _diff(file: str, lines: list[str]) -> str:
    body = "".join(f"+{ln}\n" for ln in lines)
    return f"diff --git a/{file} b/{file}\n--- /dev/null\n+++ b/{file}\n@@ -0,0 +1,{len(lines)} @@\n{body}"


def test_pack_checks_load_from_nested_skill_folders(tmp_path):
    (tmp_path / "potato-auth").mkdir()
    (tmp_path / "potato-auth" / "SKILL.md").write_text(PACK_MD, encoding="utf-8")
    (tmp_path / "_ignored").mkdir()
    (tmp_path / "_ignored" / "x.md").write_text("- Always use foo.\n", encoding="utf-8")
    std = load_standards(tmp_path)
    assert [c.id for c in std.checks] == ["potato-login", "sunset-ui", "no-axios"]
    assert any("check 4 skipped" in w for w in std.warnings)       # bad regex, not fatal
    assert any("PotatoGuard" in r.text for r in std.rules)
    assert not any("foo" in r.text for r in std.rules)


def test_pack_checks_find_violations(tmp_path):
    from backend.adapters.skills import run_checks
    (tmp_path / "SKILL.md").write_text(PACK_MD, encoding="utf-8")
    std = load_standards(tmp_path)
    app = "frontend/src/pages/App.tsx"
    (tmp_path / "frontend/src/pages").mkdir(parents=True)
    lines = ["export const A = () => <Route path='/p' element={<P/>} />", "<button>x</button>"]
    (tmp_path / app).write_text("\n".join(lines), encoding="utf-8")
    api = "frontend/src/api.ts"
    (tmp_path / api).write_text("import axios from 'axios'\n", encoding="utf-8")
    diff = _diff(app, lines) + _diff(api, ["import axios from 'axios'"])
    found = {(f.rule_id, f.file, f.line) for f in run_checks(diff, tmp_path, make_settings(), std)}
    assert found == {("potato-login", app, 1), ("sunset-ui", app, 2), ("no-axios", api, 1)}
    # guarded route passes; a file without a route is not asked for the guard
    ok = ["export const A = () => <PotatoGuard><Route path='/p' /></PotatoGuard>"]
    (tmp_path / app).write_text(ok[0], encoding="utf-8")
    other = "frontend/src/util.tsx"
    found2 = {f.rule_id for f in run_checks(_diff(app, ok) + _diff(other, ["export const x = 1"]),
                                            tmp_path, make_settings(), std)}
    assert found2 == set()


async def test_gate_flags_a_feature_shipped_without_tests(harness):
    from backend.models import Task
    h = harness
    git_, scout, st = await _prepared(h)
    st.tasks = [Task(id="T-01", title="multiply", description="d", target_files=["calc/ops.py"],
                     test_targets=[], status="DONE")]
    rep = await final_gate(st, git=git_, settings=h.settings, scout=scout,
                           standards=CompiledStandards())
    assert rep.needs_tests
    assert any(f["rule_id"] == "testing-required" and f["severity"] == "BLOCKER"
               for f in rep.findings)
    git_.register_factory_test("tests/test_multiply.py")
    rep2 = await final_gate(st, git=git_, settings=h.settings, scout=scout,
                            standards=CompiledStandards())
    assert not rep2.needs_tests and not any(f["rule_id"] == "testing-required"
                                            for f in rep2.findings)
