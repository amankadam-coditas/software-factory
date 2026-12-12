"""ForgeLine CLI entrypoint.

  serve [--repo PATH]                       start the server only (UI, proxy, API)
  preflight --repo PATH [--clone URL] [--json]
                                            check models, push, freeze, telemetry, skills,
                                            OpenCode and budgets; non-zero exit on any fail
  run --repo PATH --feature FILE [--clone URL] [--dark] [--no-listen]
                                            start the server and a new run (cloning URL
                                            into PATH first); it then listens for change
                                            requests and GitHub issues until the freeze
  resume --repo PATH                        continue from .factory/state.json
  cr --repo PATH (--text TEXT | --file FILE) drop a change request into the inbox
  export --repo PATH --out FILE.zip         bundle .factory/ (reports, logs, ledger) for judges
  probe                                     probe configured models
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _cmd_probe(_args) -> int:
    from scripts.probe_models import main
    return asyncio.run(main())


async def _serve(ctx, orchestrate=None) -> int:
    import uvicorn

    from backend.app import create_app

    app = create_app(ctx)
    config = uvicorn.Config(app, host="127.0.0.1", port=ctx.settings.PROXY_PORT,
                            log_level="warning", loop="asyncio", lifespan="on")
    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve())
    # Wait until the proxy is listening before any agent needs it.
    for _ in range(200):
        if server.started or server_task.done():
            break
        await asyncio.sleep(0.05)
    if server_task.done():
        server_task.result()
        return 1
    code = 0
    try:
        if orchestrate is None:
            await server_task
        else:
            code = await orchestrate()
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(server_task, timeout=10)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
    return code


def _ensure_checkout(args) -> int:
    """Clone --clone URL into --repo when asked; 0 when --repo is a git checkout."""
    repo = Path(args.repo).resolve()
    url = getattr(args, "clone", None)
    if url and not (repo / ".git").exists():
        from backend.config import get_settings
        from backend.core.clone import clone_repo
        ok, msg = asyncio.run(clone_repo(url, repo, get_settings().CLONE_TIMEOUT_SEC))
        print(msg, file=sys.stdout if ok else sys.stderr)
        if not ok:
            return 2
    if not (repo / ".git").exists():
        print(f"{repo} is not a git repository", file=sys.stderr)
        return 2
    return 0


def _cmd_serve(args) -> int:
    from backend.app import build_context
    from backend.config import get_settings

    repo = Path(args.repo).resolve() if getattr(args, "repo", None) else None
    if repo is not None and not (repo / ".git").exists():
        print(f"{repo} is not a git repository", file=sys.stderr)
        return 2
    ctx = build_context(get_settings(), (repo or Path.cwd()) / ".factory", repo=repo,
                        projects_file=Path(__file__).resolve().parent / "projects.json")
    if repo is not None:
        ctx.extras["projects"].add(repo)
    print(f"ForgeLine serving on http://127.0.0.1:{ctx.settings.PROXY_PORT}"
          + ("" if repo else "  (start a run from the control room, or bind with --repo)"))
    try:
        return asyncio.run(_serve(ctx))
    except KeyboardInterrupt:
        return 130


def _cmd_preflight(args) -> int:
    from backend import preflight
    from backend.config import get_settings

    if _ensure_checkout(args):
        return 2
    repo = Path(args.repo).resolve()
    checks = asyncio.run(preflight.run_preflight(get_settings(), repo))
    print(preflight.to_json(checks) if args.json else preflight.render(checks))
    return 0 if all(c.ok for c in checks) else 1


def _cmd_run(args, resume: bool = False) -> int:
    from backend.app import build_context
    from backend.config import get_settings
    from backend.core.orchestrator import build_orchestrator

    settings = get_settings()
    if _ensure_checkout(args):
        return 2
    repo = Path(args.repo).resolve()
    if getattr(args, "dark", False):
        settings.DARK_FACTORY_MODE = True
    ctx = build_context(settings, repo / ".factory", repo=repo)
    ctx.extras["run_owner"] = "cli"

    async def orchestrate() -> int:
        orch = build_orchestrator(ctx, listen=not getattr(args, "no_listen", False))
        if resume:
            await orch.resume()
        else:
            feature = Path(args.feature).read_text(encoding="utf-8")
            await orch.run(feature)
        st = ctx.store.load()
        return 0 if st and st.stage in ("LISTEN", "DONE") else 1

    print(f"ForgeLine control room: http://127.0.0.1:{settings.PROXY_PORT}")
    try:
        return asyncio.run(_serve(ctx, orchestrate))
    except KeyboardInterrupt:
        print("stopped; continue with `run_factory.py resume`", file=sys.stderr)
        return 130


def _cmd_cr(args) -> int:
    from backend.adapters.change_request import drop_in_inbox

    repo = Path(args.repo).resolve()
    if not (repo / ".git").exists():
        print(f"{repo} is not a git repository", file=sys.stderr)
        return 2
    text = args.text if args.text is not None else Path(args.file).read_text(encoding="utf-8")
    if not text.strip():
        print("the change request is empty", file=sys.stderr)
        return 2
    path = drop_in_inbox(repo / ".factory", text)
    print(f"change request queued: {path}")
    return 0


def _cmd_export(args) -> int:
    from backend.config import get_settings
    from backend.core.run_report import export_bundle

    factory = Path(args.repo).resolve() / ".factory"
    if not factory.is_dir():
        print(f"no run files in {factory}", file=sys.stderr)
        return 2
    out = Path(args.out).resolve()
    if factory in out.parents:
        print("write the bundle outside .factory/", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(export_bundle(factory, get_settings()))
    print(f"run bundle written: {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="run_factory")
    sub = p.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("serve")
    sv.add_argument("--repo", help="bind the server to a repo so the UI can start a run in it")
    pf = sub.add_parser("preflight")
    pf.add_argument("--repo", required=True)
    pf.add_argument("--json", action="store_true", help="print the checks as JSON")
    pf.add_argument("--clone", help="git URL or owner/name to clone into --repo first")
    r = sub.add_parser("run")
    r.add_argument("--repo", required=True)
    r.add_argument("--feature", required=True)
    r.add_argument("--dark", action="store_true")
    r.add_argument("--clone", help="git URL or owner/name to clone into --repo first")
    r.add_argument("--no-listen", action="store_true",
                   help="exit once the build is idle instead of waiting for change requests")
    rs = sub.add_parser("resume")
    rs.add_argument("--repo", required=True)
    rs.add_argument("--no-listen", action="store_true")
    c = sub.add_parser("cr")
    c.add_argument("--repo", required=True)
    src = c.add_mutually_exclusive_group(required=True)
    src.add_argument("--text")
    src.add_argument("--file")
    ex = sub.add_parser("export")
    ex.add_argument("--repo", required=True)
    ex.add_argument("--out", required=True, help="zip file to write")
    sub.add_parser("probe")
    args = p.parse_args(argv)
    if args.cmd == "probe":
        return _cmd_probe(args)
    if args.cmd == "serve":
        return _cmd_serve(args)
    if args.cmd == "preflight":
        return _cmd_preflight(args)
    if args.cmd == "run":
        return _cmd_run(args)
    if args.cmd == "resume":
        return _cmd_run(args, resume=True)
    if args.cmd == "cr":
        return _cmd_cr(args)
    if args.cmd == "export":
        return _cmd_export(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
