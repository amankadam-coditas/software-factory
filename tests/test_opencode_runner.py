from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from backend.core import opencode_runner
from backend.core.opencode_runner import AgentRunner
from backend.models import Event
from backend.proxy.llm_proxy import KeyRegistry
from tests.conftest import make_settings

FAKE = Path(__file__).parent / "fakes" / "fake_opencode.py"


def fake_bin() -> str:
    return f'"{sys.executable}" "{FAKE}"'


@pytest.fixture
def runner(tmp_path):
    events: list[Event] = []
    s = make_settings(OPENCODE_BIN=fake_bin(), PROXY_PORT=8123, PROMPT_ARG_MAX_CHARS=200)
    r = AgentRunner(s, KeyRegistry(), emit=events.append, home=tmp_path / "oc-home",
                    kill_grace_s=1)
    r.events_seen = events
    return r


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    import os
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_parses_events_session_and_final_text(runner, tmp_path, monkeypatch):
    record = tmp_path / "rec.jsonl"
    monkeypatch.setenv("FAKE_OC_RECORD", str(record))
    monkeypatch.setenv("UPSTREAM_API_KEY", "must-not-leak")
    monkeypatch.setenv("PWD", str(tmp_path / "somewhere-else"))
    repo = tmp_path / "repo"
    repo.mkdir()
    res = await runner.run("add a file", agent="build", tier="coding", repo=repo,
                           task_id="T-01", stage="BUILD", timeout_s=60)
    assert res.exit_code == 0 and res.ok
    assert res.session_id and res.session_id.startswith("ses_fake_")
    assert res.final_text == "Done. Edited the file."
    assert [e["type"] for e in res.events][:1] == ["step_start"]
    rec = json.loads(record.read_text().splitlines()[0])
    argv = rec["argv"]
    assert argv[:5] == ["run", "--format", "json", "--agent", "build"]
    assert "factory-proxy/coding" in argv and "--auto" in argv
    assert argv[-1] == "add a file"
    assert Path(rec["cwd"]).resolve() == repo.resolve()
    # The agent must be anchored to the target repo, never to an inherited $PWD.
    assert Path(rec["pwd"]).resolve() == repo.resolve()
    assert Path(argv[argv.index("--dir") + 1]).resolve() == repo.resolve()
    assert rec["has_upstream_key"] is False
    cfg = json.loads(rec["config"])
    prov = cfg["provider"]["factory-proxy"]
    assert prov["options"]["baseURL"] == "http://127.0.0.1:8123/v1"
    assert prov["options"]["apiKey"].startswith("fl-T-01-")
    assert cfg["permission"] == {"edit": "allow", "bash": "allow", "webfetch": "deny"}
    assert cfg["enabled_providers"] == ["factory-proxy"]
    # key revoked once the run ends
    assert runner.registry.lookup(prov["options"]["apiKey"]) is None
    types = [e.type for e in runner.events_seen]
    assert "agent_event" in types and types[-1] == "agent_finished"


async def test_state_home_fresh_data_home_shared(runner, tmp_path, monkeypatch):
    record = tmp_path / "rec.jsonl"
    monkeypatch.setenv("FAKE_OC_RECORD", str(record))
    for _ in range(2):
        await runner.run("x", agent="plan", tier="fast", repo=tmp_path, task_id="P",
                         stage="PLAN", timeout_s=60)
    a, b = [json.loads(line) for line in record.read_text().splitlines()]
    assert a["xdg_state"] != b["xdg_state"]
    assert a["xdg_data"] == b["xdg_data"]


async def test_session_id_is_passed_through(runner, tmp_path, monkeypatch):
    record = tmp_path / "rec.jsonl"
    monkeypatch.setenv("FAKE_OC_RECORD", str(record))
    res = await runner.run("fix it", agent="build", tier="coding", repo=tmp_path,
                           task_id="T-02", stage="BUILD", timeout_s=60, session_id="ses_abc")
    assert res.session_id == "ses_abc"
    argv = json.loads(record.read_text())["argv"]
    assert argv[argv.index("--session") + 1] == "ses_abc"


async def test_long_prompt_goes_through_file(runner, tmp_path, monkeypatch):
    record = tmp_path / "rec.jsonl"
    monkeypatch.setenv("FAKE_OC_RECORD", str(record))
    prompt = "do the thing " * 50
    await runner.run(prompt, agent="build", tier="coding", repo=tmp_path, task_id="T-03",
                     stage="BUILD", timeout_s=60)
    argv = json.loads(record.read_text())["argv"]
    file_arg = next(a for a in argv if a.startswith("--file="))
    assert Path(file_arg.split("=", 1)[1]).read_text(encoding="utf-8") == prompt
    assert prompt not in argv


async def test_budget_sentinel_sets_flag(runner, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_OC_MODE", "budget")
    res = await runner.run("x", agent="build", tier="coding", repo=tmp_path, task_id="T-04",
                           stage="BUILD", timeout_s=60)
    assert res.budget_exhausted and not res.ok


async def test_timeout_kills_whole_group(runner, tmp_path, monkeypatch):
    pid_file = tmp_path / "child.pid"
    monkeypatch.setenv("FAKE_OC_MODE", "sleep")
    monkeypatch.setenv("FAKE_OC_CHILD_PID", str(pid_file))
    t0 = time.monotonic()
    res = await runner.run("x", agent="build", tier="coding", repo=tmp_path, task_id="T-05",
                           stage="BUILD", timeout_s=4)
    assert res.timed_out and not res.ok
    assert time.monotonic() - t0 < 30
    child = int(pid_file.read_text())
    for _ in range(50):
        if not _pid_alive(child):
            break
        time.sleep(0.1)
    assert not _pid_alive(child), "child process survived the group kill"


async def test_module_level_run_agent_uses_configured_runner(runner, tmp_path):
    opencode_runner.configure(runner)
    try:
        res = await opencode_runner.run_agent("x", agent="build", tier="coding", repo=tmp_path,
                                              task_id="T-06", stage="BUILD", timeout_s=60)
        assert res.ok
    finally:
        opencode_runner.configure(None)


async def test_capabilities_detect_auto_flag(runner):
    caps = await runner.capabilities()
    assert caps["auto_flag"] is True
    assert caps["version"] == "1.19.6-fake"
