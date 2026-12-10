"""ForgeLine CLI entrypoint.

  serve                                     start the server only (UI, proxy, API)
  run --repo PATH --feature FILE [--dark] [--no-listen]
                                            start the server and a new run; it then
                                            listens for change requests until the freeze
  resume --repo PATH                        continue from .factory/state.json
  cr --repo PATH (--text TEXT | --file FILE) drop a change request into the inbox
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


def _cmd_serve(_args) -> int:
    from backend.app import build_context
    from backend.config import get_settings

    ctx = build_context(get_settings(), Path.cwd() / ".factory")
    print(f"ForgeLine serving on http://127.0.0.1:{ctx.settings.PROXY_PORT}")
    return asyncio.run(_serve(ctx))


def _cmd_run(args, resume: bool = False) -> int:
    from backend.app import build_context
    from backend.config import get_settings
    from backend.core.orchestrator import build_orchestrator

    settings = get_settings()
    repo = Path(args.repo).resolve()
    if not (repo / ".git").exists():
        print(f"{repo} is not a git repository", file=sys.stderr)
        return 2
    if getattr(args, "dark", False):
        settings.DARK_FACTORY_MODE = True
    ctx = build_context(settings, repo / ".factory", repo=repo)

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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="run_factory")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    r = sub.add_parser("run")
    r.add_argument("--repo", required=True)
    r.add_argument("--feature", required=True)
    r.add_argument("--dark", action="store_true")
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
    sub.add_parser("probe")
    args = p.parse_args(argv)
    if args.cmd == "probe":
        return _cmd_probe(args)
    if args.cmd == "serve":
        return _cmd_serve(args)
    if args.cmd == "run":
        return _cmd_run(args)
    if args.cmd == "resume":
        return _cmd_run(args, resume=True)
    if args.cmd == "cr":
        return _cmd_cr(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
