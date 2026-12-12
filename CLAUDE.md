# ForgeLine

An autonomous software factory: a feature request plus an unknown git repo becomes green, pushed commits, hands-off, before a code freeze. One FastAPI process hosts the orchestrator, an OpenAI-compatible LLM proxy and adapters. OpenCode subprocesses do all code editing.

- Design contract: `build-spec-for-software-factory.md`. It wins over everything else.
- Project overview and module map: `Docs/PROJECT_CONTEXT.md`.
- Operator guide: `HOW_TO_RUN.md`.

## Commands (Windows, PowerShell)

```powershell
uv sync                                   # Python deps (.venv, Python 3.13)
uv run pytest -q                          # full suite, about 8 min; run it in the background
uv run pytest tests/test_m4_loop.py -q    # one file
uv run python run_factory.py probe        # one tool call per configured model (spends credits)
uv run python run_factory.py preflight --repo <path>
uv run python run_factory.py run --repo <path> --feature feature.md [--dark] [--no-listen]
uv run python run_factory.py resume --repo <path>
uv run python run_factory.py serve [--repo <path>]   # control room on http://127.0.0.1:8000
cd frontend; npm install; npm run build   # control room; `npm run typecheck` for TS only
```

## Invariants to uphold in every change

1. Pushed HEAD is always green: commit only after verification, push right after, roll back what can't pass.
2. Pass or fail comes from exit codes and parsed per-test results, never from model text.
3. Contract tokens from the feature request and change requests are used verbatim.
4. Tests that existed at `base_commit_sha` are never modified or deleted.
5. The deadline governor gates all work: ship less, never ship red.
6. Scope fence: no unrelated refactors, renames, reformatting or dependency upgrades.
7. Every human input is a typed event and goes into telemetry.
8. Factory files stay in `<repo>/.factory/`, excluded through `.git/info/exclude`. Never edit the target repo's `.gitignore`. The only exception is the run trail (`TRAIL_DIR`, `TRAIL_DOC`), which the factory commits itself, scrubbed of secrets, and keeps out of its own diffs and reviews.
9. Every subprocess, retry, model session and wait is bounded by a config value. Add a setting rather than a magic number.

## Code conventions

- Configuration comes only from `.env` through `backend/config.py` (`Settings`). Event-provided values (provider, models, telemetry, standards) are never hard-coded.
- Shared data shapes live in `backend/models.py` (Pydantic v2). Extend them there.
- State changes go through `StateStore` (atomic `state.json` save plus an `emit` to `events.jsonl` and SSE). The UI and telemetry only subscribe to events, so a new behaviour needs an event.
- Subprocesses use `asyncio.create_subprocess_exec` with a timeout. Never use `shell=True`. Anything that can spawn children, such as agents and test runs, goes through `backend/core/proc.py` so the whole tree can be killed.
- Models are reached only through the proxy, with a per-task key. Never call the upstream directly from stage code.
- Prompts are Jinja2 templates in `backend/prompts/`, rendered with StrictUndefined through `backend/core/prompting.py`.
- Paths use `pathlib`; git paths are normalised to `/`.
- Keep the Windows behaviour working: Job Object tree kill, the native OpenCode binary rather than the `.ps1` shim, prompts over `PROMPT_ARG_MAX_CHARS` passed as `--file=`, and the default Proactor event loop.

## Tests

- pytest with `asyncio_mode=auto` and respx for upstream HTTP. Fixture repos are in `tests/fixtures/` (`py_app`, `node_app`); git tests use temp repos with bare remotes.
- The fake agent `tests/fakes/fake_opencode.py` stands in for OpenCode through `OPENCODE_BIN`. Unit and integration tests must never reach a real model.
- Each invariant a change touches needs a test that proves it.
- Name helpers so pytest won't collect them (for example `make_test`, not `test_file`).

## Safety rules

- `.env` holds the real `UPSTREAM_API_KEY`. Never print, log, commit or send it anywhere other than the configured upstream.
- Runtime models are open-weight only. Never wire in a proprietary model.
- Live runs, `probe` and the `pick-factory-model` skill spend provider credits. Say so before starting them.
- Commit or push only when the user asks. `projects.json` and `.factory/` are local and gitignored.
- Put scratch repos and temporary files outside this repo.

## Project skills

- `pick-factory-model`: re-rank provider models for the coding, fallback and fast tiers after a provider or key change (`.claude/skills/pick-factory-model/scripts/rank_models.py`, run from the repo root).
- `multica-style-ui`: the control room's visual style.
