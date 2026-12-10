"""A stand-in for `opencode` used by tests (set OPENCODE_BIN="<python> <this file>").

Modes (env FAKE_OC_MODE):
  ok      print a short NDJSON session and exit 0 (default)
  sleep   spawn a child that sleeps, print its pid to FAKE_OC_CHILD_PID, then sleep
  budget  print an error event carrying the proxy's budget sentinel and exit 1
  script  pop the next step from the JSON list in FAKE_OC_SCRIPT:
          {"writes": {path: content}, "deletes": [path], "text": str, "exit": int,
           "sleep": float}
Every `run` call is appended to FAKE_OC_RECORD (JSON lines) when set.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def arg_value(argv: list[str], flag: str) -> str | None:
    if flag in argv:
        i = argv.index(flag)
        return argv[i + 1] if i + 1 < len(argv) else None
    return None


def next_step(script_path: Path) -> dict:
    steps = json.loads(script_path.read_text(encoding="utf-8"))
    if not steps:
        return {"text": "nothing left to do", "exit": 0}
    step = steps.pop(0)
    script_path.write_text(json.dumps(steps), encoding="utf-8")
    return step


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] == ["--version"]:
        print("1.19.6-fake")
        return 0
    if argv[:2] == ["run", "--help"]:
        print("opencode run [message..]\n  --auto  auto-approve\n  --pure  no plugins")
        return 0
    if argv[:1] != ["run"]:
        return 2

    session = arg_value(argv, "--session") or f"ses_fake_{os.getpid()}"
    record = os.environ.get("FAKE_OC_RECORD")
    if record:
        cfg_path = os.environ.get("OPENCODE_CONFIG", "")
        cfg = Path(cfg_path).read_text(encoding="utf-8") if cfg_path and Path(cfg_path).exists() else ""
        with open(record, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "config": cfg,
                                 "has_upstream_key": "UPSTREAM_API_KEY" in os.environ,
                                 "xdg_state": os.environ.get("XDG_STATE_HOME"),
                                 "pwd": os.environ.get("PWD"),
                                 "xdg_data": os.environ.get("XDG_DATA_HOME")}) + "\n")

    mode = os.environ.get("FAKE_OC_MODE", "ok")
    base = {"timestamp": int(time.time() * 1000), "sessionID": session}
    emit({**base, "type": "step_start", "part": {"type": "step-start"}})

    if mode == "sleep":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        pid_file = os.environ.get("FAKE_OC_CHILD_PID")
        if pid_file:
            Path(pid_file).write_text(str(child.pid))
        emit({**base, "type": "text", "part": {"type": "text", "text": "working..."}})
        time.sleep(120)
        return 0

    if mode == "budget":
        emit({**base, "type": "error", "error": {"name": "APIError", "data": {
            "message": '{"error":{"code":"forgeline_budget_exhausted","message":"cap"}}'}}})
        return 1

    step = {"text": "Done. Edited the file.", "exit": 0}
    if mode == "script":
        step = next_step(Path(os.environ["FAKE_OC_SCRIPT"]))
    if step.get("sleep"):
        time.sleep(float(step["sleep"]))
    for rel, content in (step.get("writes") or {}).items():
        p = Path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        emit({**base, "type": "tool_use", "part": {"type": "tool", "tool": "write",
              "state": {"status": "completed", "input": {"filePath": rel}}}})
    for rel in step.get("deletes") or []:
        Path(rel).unlink(missing_ok=True)
    emit({**base, "type": "step_finish", "part": {"type": "step-finish", "reason": "tool-calls"}})
    emit({**base, "type": "step_start", "part": {"type": "step-start"}})
    emit({**base, "type": "text", "part": {"type": "text", "text": step.get("text", "")}})
    emit({**base, "type": "step_finish", "part": {"type": "step-finish", "reason": "stop",
          "tokens": {"input": 10, "output": 5}}})
    return int(step.get("exit", 0))


if __name__ == "__main__":
    sys.exit(main())
