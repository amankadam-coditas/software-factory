# ForgeLine

An autonomous software factory. Give it a git repository and a problem statement; it plans the
work, writes the code and tests with coding agents, checks everything itself, and pushes green
commits to `main` until the code freeze. Once a job starts, people only watch, restart it, or
answer its questions; every such input is logged.

**To run it, read [INSTRUCTION.md](INSTRUCTION.md):** install, configure, start a job, and follow
it through each stage.

## What it does

- **Works on an unknown repo.** Installs every package (pnpm, npm, yarn, uv, pip), starts Docker
  Compose services, runs the existing tests to record a green baseline and maps the code.
- **Plans before it codes.** Turns the request into acceptance criteria, exact identifiers to
  keep, and small ordered tasks, each with the files it may touch and the tests that prove it.
  The last task updates the README.
- **Checks its own work.** The factory runs the tests, type check and build itself and judges
  by exit codes, never by what an agent says. Failures go back to the agent with the error; a
  task that cannot pass is rolled back. A separate QA agent writes acceptance tests from the
  spec, and a reviewer agent that did not write the code checks the diff before every push.
- **Never ships red.** Only verified commits reach `main`; tests that existed before the run
  are never edited or deleted; a deadline governor stops new work before the freeze.
- **Tests in a real browser.** Starts the app's dev servers, signs in with the repo's sample
  user, clicks through its pages, screenshots them and records browser errors.
- **Takes new stories mid-run.** From the control room, a file (Markdown, text or PDF), or new
  GitHub issues; each is planned as a delta and goes through the same checks.
- **Follows the codebase's rules.** Reads a standards pack in `skills/`, and the agent rules a UI
  library ships in its package (`agents/llms.txt` or `agents/rules.md`), before writing screens.
- **Leaves a trail.** Commits `FACTORY.md` (how it worked, how it tested itself, decisions,
  where it got stuck, human inputs) and `factory-logs/` (events, every prompt, every agent's
  output, model usage, screenshots) to `main`; every commit carries `Factory-*` trailers.
- **Reports live.** Posts its stages, a heartbeat every 60 s and `done` to a status endpoint.
- **Runs on any OpenAI-compatible endpoint.** Open-weight models work; switching provider is
  two lines of `.env`. Per-task call and token caps, and an optional spend cap, bound the cost.

## How it is built

One Python process (FastAPI) hosts the orchestrator, an OpenAI-compatible proxy that meters
every model call, and the control room UI (React). [OpenCode](https://opencode.ai) agents do all
code editing, started as bounded subprocesses.

```
scout -> plan -> build -> verify -> qa -> gate -> push -> listen -> done (freeze)
```

| Path | What lives there |
| --- | --- |
| `run_factory.py` | Command line: `serve`, `run`, `resume`, `cr`, `preflight`, `probe`, `export` |
| `backend/core/` | Orchestrator, scout, planner, builder, verifier, QA, gate, git, browser check |
| `backend/adapters/` | Telemetry, change requests, GitHub issues, standards pack, document text |
| `backend/proxy/` | Model proxy, usage ledger |
| `backend/prompts/` | Agent prompts (Jinja2 templates) |
| `frontend/` | Control room UI |
| `tests/` | pytest suite (no test reaches a real model) |
| `Docs/` | Design notes and diagrams |

More detail: [HOW_TO_RUN.md](HOW_TO_RUN.md) (operator guide and API),
[Docs/HOW_IT_WORKS.md](Docs/HOW_IT_WORKS.md) (plain-language tour),
[CLAUDE.md](CLAUDE.md) (invariants every change keeps).

## Quick start

```powershell
uv sync
cd frontend; npm install; npm run build; cd ..
Copy-Item .env.example .env        # then set the endpoint, key, models and freeze time
uv run python run_factory.py preflight --repo C:\work\target --clone https://github.com/<owner>/<repo>
uv run python run_factory.py serve --repo C:\work\target
```

Open http://127.0.0.1:8000 and click **Start a run**. The full walkthrough is in
[INSTRUCTION.md](INSTRUCTION.md).

## Development

```powershell
uv run pytest -q
cd frontend; npm run typecheck
```

## Licence

[MIT](LICENSE)
