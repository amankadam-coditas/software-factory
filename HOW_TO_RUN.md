# ForgeLine: how to run and use it

ForgeLine takes a feature request and a git repo, plans the work, builds it task by task with OpenCode (through a local LLM proxy), verifies each task against the repo's tests, runs QA and a final gate, and pushes green commits. It then listens for change requests until the code freeze.

## 1. Prerequisites

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Git, with push access to the target repo's remote
- [OpenCode](https://opencode.ai) on `PATH` (the version pinned in `OPENCODE_VERSION`), or set `OPENCODE_BIN`
- Node.js if the target repo has a JavaScript/TypeScript part
- An OpenAI-compatible upstream provider and API key (event-provided)

```powershell
uv sync
```

The control room is a React + Tailwind app in `frontend/`. Node.js 20+ is needed once, to build it:

```powershell
cd frontend; npm install; npm run build; cd ..
```

Rebuild after UI changes. For live UI work, run `npm run dev` in `frontend/` (it proxies `/api` to the server on port 8000).

## 2. Configure `.env`

```powershell
Copy-Item .env.example .env
```

Fill in at least:

| Variable | Meaning |
| --- | --- |
| `UPSTREAM_BASE_URL`, `UPSTREAM_API_KEY` | LLM provider |
| `MODEL_CODING_PRIMARY`, `MODEL_CODING_FALLBACKS`, `MODEL_FAST` | Models (fallbacks are comma-separated) |
| `CODE_FREEZE_AT` | ISO 8601 **with offset**, e.g. `2026-12-12T15:30:00+05:30` |
| `TELEMETRY_URL`, `TELEMETRY_API_KEY` | Status screen endpoint (`http://SERVER:8787/v1/events`) and team token; `TELEMETRY_FORMAT=factory_floor` sends `pipeline`, a `heartbeat` every `TELEMETRY_INTERVAL_SEC` (60), `stage_change`, `human_intervention` and `done` |
| `TARGET_BRANCH`, `GIT_REMOTE` | Where commits are pushed (default `main` / `origin`) |
| `MAX_RUN_BUDGET_USD`, `RESERVE_FOR_CR_USD` | Spend cap and the part held back for change requests (reserve must be lower) |
| `DARK_FACTORY_MODE` | `true`: escalations auto-resolve to their default; `false`: wait for a human answer |

UI libraries that ship agent rules in their package (`node_modules/<pkg>/agents/llms.txt`, see `UI_KIT_RULES_GLOB`) are found after install and fed to the planner and to every UI build prompt; new screens using raw HTML controls are flagged.

Optional standards checks: `AUTH_DEPENDENCY_NAME`, `UI_LIBRARY_IMPORT`, `BRAND_TOKENS_ONLY`. Put the event's standards pack in `skills/` (see `skills/_sample_pack/standards.md`); nested skill folders are read too. To make a rule executable, add a ```` ```forgeline-checks ```` YAML block to any pack Markdown file (format in the sample pack); `preflight` shows how many checks compiled.

## 3. Check everything before the run

```powershell
uv run python run_factory.py probe
uv run python run_factory.py preflight --repo C:\path\to\target-repo
```

- `probe` sends one forced tool call to each configured model and prints status, latency and tokens. It exits non-zero if the primary model fails.
- The run's trail is on the target branch: when the feature ships and again at the freeze (or run end) the factory commits `factory-logs/` (run report, events, ledger, every prompt, every agent's raw output, browser screenshots; secrets redacted, sizes capped by `TRAIL_*`) and a generated `FACTORY.md` (how it works, how it tested itself, decisions, where it got stuck, human inputs). Every factory commit also carries `Factory-*` trailers (task, run, tests, tokens, cost, model, human inputs), and `RUN_REPORT.md` with the run's artifacts is also pushed to the `REPORT_BRANCH` branch (default `forgeline-run-report`) after each gate and at run end, without touching the target branch. `uv run python run_factory.py export --repo <path> --out run.zip` bundles `.factory/` for judges; secrets are redacted.
- `preflight` checks: models, push dry-run to the target branch, freeze time (future, with timezone), telemetry endpoint (2xx), skills compile, OpenCode version and warm cache, and budgets. It prints PASS/FAIL per check and exits non-zero on any failure. Add `--json` for machine output.

If the OpenCode cache check fails, run one agent task once while online (for example a fixture run) so it can fetch its provider package.

## 4. Start a run

Write the feature request to a text file. Include explicit identifiers (endpoint paths, function names, status codes, flags); ForgeLine extracts these as contract tokens and checks they all appear in the result.

```powershell
uv run python run_factory.py run --repo C:\path\to\target-repo --feature feature.md
```

To have the factory clone the (private) repository itself, add `--clone <url or owner/name>`: it uses `gh repo clone` (your `gh` sign-in or `GH_TOKEN`) for GitHub, `git clone` otherwise, into `--repo`.

The control room is at **http://127.0.0.1:8000** (the `PROXY_PORT`). The server binds to localhost only.

Options:

- `--dark`: force dark-factory mode for this run
- `--no-listen`: exit when the build is idle instead of waiting for change requests

### Or start from the UI

```powershell
uv run python run_factory.py serve --repo C:\path\to\target-repo
```

Open the control room and use **Start a run**. Without `--repo`, the form also asks for the repo path. Paste the problem statement or use **Load from file** (`.md`, `.txt` or `.pdf`; a PDF's text is extracted for you to check before starting). The change request box has the same **Load from file** button.

## 5. The control room

- **Header:** stage, deadline phase (`NORMAL` / `LEAN` / `WRAP_UP` / `LOCKDOWN`), countdown to freeze, human interventions, last telemetry ping.
- **Tasks:** status, retries, commit SHA, pushed flag.
- **Tests / Spend:** baseline vs current results, regressions, QA tests added; tokens, cost, budget bar with the CR reserve marked, failover count.
- **Live log:** the last 100 LLM calls and agent events.
- **Artifacts:** spec, assumptions, QA report, compliance report, diff.
- **Change request box** and the **escalation card** (question, proposed default, countdown, answer box). An answer counts as a human intervention.

## 6. Change requests

Any of these work while the run is going or in `LISTEN`:

```powershell
uv run python run_factory.py cr --repo C:\path\to\target-repo --text "Make /api/items return 404 for unknown ids"
uv run python run_factory.py cr --repo C:\path\to\target-repo --file cr.md
```

or use the control room, or `POST /api/change-request` with `{"text": "...", "operator_relayed": true}`. New stories also arrive on their own: with `GITHUB_ISSUES=true` the factory polls the target repo's open GitHub issues every `GITHUB_ISSUES_POLL_SEC` and queues each new one (issues already open at run start are left alone unless `GITHUB_ISSUES_INCLUDE_EXISTING=true`). A CR that arrives mid-task may interrupt it, depending on how far along it is; the CR is then planned as delta tasks and absorbed.

## 7. Stop and resume

Ctrl+C stops the run; state is in `<repo>\.factory\state.json` and the remote already holds the last green commit.

```powershell
uv run python run_factory.py resume --repo C:\path\to\target-repo
```

A run that is not finished cannot be restarted from the UI; resume it instead.

## 8. What you get

In `<repo>\.factory\`: `INCEPTION_SPEC.md`, `ASSUMPTIONS.md`, `TASKS.json`, `REPO_MAP.md`, `CONTRACT_TOKENS.json`, `QA_REPORT.json`, `COMPLIANCE_REPORT.json`, `baseline.json`, `state.json`, plus `events.jsonl` and `ledger.jsonl` (spend). Commits are pushed to `TARGET_BRANCH`, including the plan's last task, which updates the README for the feature (`README_TASK`), and the trail commits (`factory-logs/`, `FACTORY.md`). Before the trail is committed, the factory starts the app's dev servers and opens it in headless Chrome (`BROWSER_*`): it clicks through the home page's links and the spec's routes, screenshots each page into `.factory/screens/`, and records browser errors and which spec test ids are on screen (`BROWSER_REPORT.json`; advice, never a gate). When the freeze nears, the factory stops starting work, resets to the last green commit and confirms the push.

## 9. API summary

| Route | Purpose |
| --- | --- |
| `GET /api/state` | Run state, deadline, budget, telemetry, open escalations |
| `GET /api/events` | SSE event stream (last 200 replayed) |
| `GET /api/artifacts/{name}` | A file from `.factory/` (allow-listed) |
| `GET /api/diff` | `git diff base..HEAD` |
| `POST /api/run` | Start a run `{repo, feature}` |
| `POST /api/change-request` | Submit a CR |
| `GET /api/escalations` | Open escalations |
| `POST /api/escalations/{id}/answer` | Answer one `{response}` |

## 10. Tests

```powershell
uv run pytest -q
```

The full suite takes about 8 minutes.

## Troubleshooting

- **`preflight` fails on telemetry:** `TELEMETRY_URL` is empty or unreachable; the run itself never blocks on telemetry, but preflight requires a 2xx.
- **Port in use:** change `PROXY_PORT`.
- **Push fails:** check `GIT_REMOTE`/`TARGET_BRANCH` and credentials; `preflight` runs the same dry-run.
- **Budget exhausted:** raise `MAX_RUN_BUDGET_USD`; once spend reaches `MAX_RUN_BUDGET_USD - RESERVE_FOR_CR_USD`, only CR work and required tasks continue.
