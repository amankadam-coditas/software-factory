# ForgeLine: project context

ForgeLine is an autonomous software factory. You give it a feature request and a git repository it has never seen. It reads the repo, plans the work, has an open-weight model write the code through OpenCode, verifies every change against the repo's own tests, and pushes only green commits. It keeps going until a hard code freeze, and it absorbs a change request that arrives mid-run without anyone writing code.

This file describes what was built and why it is built that way. For how to install and run it, see [HOW_TO_RUN.md](../HOW_TO_RUN.md). The full design contract is [build-spec-for-software-factory.md](../build-spec-for-software-factory.md). When this file and the spec disagree, the spec wins.

## 1. The problem it solves

The target setting is a timed event:

- **Unknown repo.** The target repo, its stack and its test framework are only revealed at run time. Python and JavaScript/TypeScript must work, including a Python backend with a React frontend.
- **Time box.** A run has about 60–90 minutes before a hard code freeze. The last commit pushed before the freeze is the result.
- **Hands-off.** No human edits code. Any human input (an escalation answer, a relayed change request, a restart) is logged and reported.
- **Open-weight models only.** Models are reached through one OpenAI-compatible endpoint with a credit-limited key. The factory never calls a proprietary model.
- **A change request arrives mid-run** and must be absorbed.

When two goals conflict, the spec ranks them. First comes a working feature that passes existing and unseen tests. Then come following the organization's standards, minimal human intervention, clear stage handoffs, self-testing, understanding the repo before writing code, low spend, and finally operator UI.

## 2. Invariants

Every module upholds these, and the tests prove them:

1. **Always shippable.** The pushed HEAD is green. A change is committed only after verification passes, and pushed right after the commit. A change that can't pass is rolled back.
2. **Exit codes decide.** Pass or fail comes only from process exit codes and parsed per-test results. Model text is never treated as verification.
3. **Verbatim contracts.** Every identifier in the feature request or a change request is used character for character. The final gate checks each one.
4. **Original tests are immutable.** No file that was a test at `base_commit_sha` may be modified or deleted. The factory tracks the tests it creates separately.
5. **The deadline wins.** When time is short, ship less, never ship red.
6. **Scope fence.** No unrelated refactors, renames, reformatting or dependency upgrades.
7. **No silent human input.** Every human action is a typed event and is reported in telemetry.
8. **Factory files never pollute the repo.** Working files live in `<repo>/.factory/`, excluded through `.git/info/exclude`. The repo's `.gitignore` is never touched.
9. **Bounded everything.** Every subprocess, retry loop, model session and wait has a hard limit from config.

## 3. Architecture

One FastAPI process on `127.0.0.1:<PROXY_PORT>` (default 8000) hosts:

- **the orchestrator**, a state machine that drives the stages;
- **an OpenAI-compatible LLM proxy** at `/v1`, the only way any agent reaches a model;
- **the adapters**: change requests, standards, telemetry;
- **the HTTP API, SSE event stream and the React control room**.

OpenCode is the only component that edits code. It runs as a headless subprocess per task (`opencode run --auto --format json`) and talks to the model only through the proxy, using a per-task key. The git manager commits, pushes and rolls back. The coding agent never does.

```
feature.md ──► Orchestrator ──► Scout ─► Planner ─► [Builder ─► Verifier] × tasks ─► QA ─► Gate ─► LISTEN
                  │   ▲              (OpenCode subprocesses)                                     │
                  │   └── Deadline governor · CR queue · Escalations · Telemetry ◄───────────────┘
                  ▼
             LLM proxy (/v1) ──► upstream provider (NVIDIA build, open-weight models)
                  │
             ledger.jsonl (tokens, cost, failovers per task key)
```

### Stages

`IDLE → SCOUT → PLAN → BUILD ⇄ VERIFY (per task) → QA → GATE → LISTEN → DONE`. `FAILED` and `WAITING_FOR_HUMAN` can be reached from several stages. A change request in `LISTEN` loops back through `PLAN → BUILD → … → GATE`.

### Deadline phases

The governor measures time against the effective freeze, `CODE_FREEZE_AT − SAFETY_MARGIN_MIN`:

| Phase | Starts at | Effect |
| --- | --- | --- |
| `NORMAL` | — | everything allowed |
| `LEAN` | 25 min left | no LLM compliance review, one QA pass, at most one fix retry |
| `WRAP_UP` | 15 min left | no new task starts |
| `LOCKDOWN` | 8 min left | kill the worker, reset to the last green commit, confirm the push |

While a change request is still expected, optional work is refused once less than `RESERVE_FOR_CR_MIN` minutes remain before `WRAP_UP`.

## 4. Module map

### Foundation (M1–M2)

| Module | Role |
| --- | --- |
| `backend/config.py` | `Settings` (pydantic-settings, `.env` only), model chains per tier (`coding`, `fast`; the fast tier falls back to the coding chain) |
| `backend/models.py` | Shared Pydantic models: `RunState`, `Task`, `Plan`, `Spec`, `Stage`, `DeadlinePhase`, `ChangeRequest`, `Escalation`, `LedgerEntry`, `TelemetrySnapshot`, … |
| `backend/state_store.py` | Atomic `state.json` saves (tmp, fsync, replace), `events.jsonl`, SSE fan-out with a 200-event replay buffer |
| `backend/proxy/llm_proxy.py`, `ledger.py` | Per-task keys `fl-<task>-<nonce>` pinned to a model, byte-for-byte streaming pass-through, retry then failover on 429/5xx before the first byte, RPM throttle, turn and token caps (sentinel `forgeline_budget_exhausted`), run budget with a CR reserve, ledger |
| `backend/core/opencode_runner.py` | `run_agent(...)`: per-call `opencode.json`, fresh config and state dirs, NDJSON events, session capture for fix retries, prompts over `PROMPT_ARG_MAX_CHARS` passed as a file, timeout that kills the whole process tree |
| `backend/core/proc.py` | Process-tree ownership: a Windows Job Object, or a POSIX process group |
| `backend/core/git_manager.py` | Bounded git calls, commit and push (three tries, then `PushFailed`), `reset_hard` that keeps `.factory/`, original-test snapshot, `factory_tests.json` |

### Stages (M3–M4, M6)

| Module | Role |
| --- | --- |
| `backend/core/scout.py` | Stack detection, installs (`.factory/venv` fallback), baseline per test, `known_failing`, `env_blocked`, test strategy, `REPO_MAP.md` with a symbol map |
| `backend/core/test_results.py`, `verifier.py` | JUnit, jest and vitest parsing with stable test IDs; `verify()` returns a verdict by test ID against the baseline, ignoring known failures |
| `backend/core/contract_tokens.py` | Extracts verbatim identifiers (code spans, quoted strings, endpoints, paths, flags, status codes, identifiers) and checks coverage over a diff |
| `backend/core/planner.py` | `plan()`: 2–6 tasks as JSON, one repair in the same session, writes `INCEPTION_SPEC.md`, `TASKS.json`, `ASSUMPTIONS.md`; also delta plans for replans and change requests |
| `backend/core/builder.py` | Renders the build or fix prompt, runs the agent, then a diff guard: no change, an original test touched, lockfile or manifest edits outside a dependency task, too many files outside the targets, `.github/` |
| `backend/core/qa_agent.py` | A fresh session writes tests from the spec only into `test_forgeline_<slug>` or `<slug>.forgeline.test.<ext>` files. One triage round; anything still failing is dropped. Tests are committed only when green |
| `backend/core/gate.py` | Final gate: full suite against the baseline, contract coverage (one targeted fix task), standards checks, a scan of added lines (secrets, debug statements, focused tests, TODOs), optional LLM compliance review, `COMPLIANCE_REPORT.json`, HEAD pushed |
| `backend/prompts/*.md` | Jinja2 templates (StrictUndefined): `plan`, `build_task`, `fix_task`, `delta_plan`, `qa_author`, `qa_triage`, `compliance_review` |

### Control (M5–M6)

| Module | Role |
| --- | --- |
| `backend/core/orchestrator.py` | The state machine: scout, plan, recover, task loop, final push, QA and gate, then listen. Fix retries reuse the session; a failing task is rolled back to its base SHA and replanned or skipped along with its dependents. `resume()` recovers from `state.json` |
| `backend/core/deadline.py` | `DeadlineGovernor`: the current phase, `may_start(kind)`, fix-retry limits, a watcher that drives lockdown |
| `backend/adapters/change_request.py` | One persistent queue fed by three channels: the `.factory/inbox/` drop folder, `POST /api/change-request`, and a poller on `CR_POLL_URL`. Duplicates are removed. A CR can interrupt the current task |
| `backend/core/escalation.py` | The only way the factory asks a human, and only for four conditions. In dark-factory mode, or after `ESCALATION_TIMEOUT_SEC`, it applies the default and records `[AUTO-RESOLVED]` |
| `backend/adapters/skills.py` | Compiles the standards pack in `skills/` (Markdown or YAML; folders starting with `_` are skipped) into rules and dependencies, and runs deterministic checks (auth dependency, UI library, brand tokens) |
| `backend/adapters/telemetry.py` | Heartbeat plus debounced trigger POSTs to `TELEMETRY_URL`, with an outbox for failed sends. It never raises |

### Operator surface (M7 and later)

| Module | Role |
| --- | --- |
| `backend/app.py` | API: state, SSE events, artifacts, diff, task detail, history, usage, run start, stop and resume, change requests, escalations, projects, preflight. Serves `frontend/dist` |
| `backend/preflight.py` | Checks models, a push dry-run, the freeze time, telemetry, skills, OpenCode version and cache, and budgets |
| `backend/projects.py` | Registry of target repos in `projects.json` (gitignored), validation, clone, native folder picker |
| `backend/history.py` | Run history and per-model spend with a failover breakdown, read from `.factory/` files |
| `frontend/` | React 19, Vite, Tailwind v4 and Base UI control room: overview, tasks drawer, live log, model spend, CRs, escalations, history, project switcher, start-run dialog, preflight |
| `run_factory.py` | CLI: `serve`, `preflight`, `run`, `resume`, `cr`, `probe` |
| `scripts/probe_models.py` | One forced tool call per configured model |

## 5. Files a run produces (`<repo>/.factory/`)

| File | Written by | Purpose |
| --- | --- | --- |
| `state.json`, `events.jsonl` | state store | Checkpoint for resume; event log for SSE replay and history |
| `REPO_MAP.md`, `baseline.json` | scout | Repo understanding; per-test baseline |
| `CONTRACT_TOKENS.json`, `INCEPTION_SPEC.md`, `TASKS.json`, `ASSUMPTIONS.md` | planner | The plan and its contract |
| `factory_tests.json` | git manager | Tests created by the factory, which later work may change |
| `QA_REPORT.json`, `COMPLIANCE_REPORT.json` | QA, gate | Reports |
| `ledger.jsonl`, `telemetry_outbox.jsonl` | proxy, telemetry | Spend; unsent telemetry |
| `change_requests.json`, `inbox/` | CR queue | CR persistence and the drop folder |
| `venv/`, `results/`, `prompts/` | scout, verifier, runner | Working files |

## 6. Provider and model choice

The provider is NVIDIA build (`https://integrate.api.nvidia.com/v1`). The current `.env` choice:

- primary `mistralai/mistral-large-4-1t-a52b`;
- fallbacks `nvidia/nemotron-3-ultra-550b-a55b`, then `moonshotai/kimi-k3.1-pro`;
- fast tier `thinkingmachines/inkling-2-mini`.

Mistral Large 4 was the only large model that made reliable forced and auto tool calls with short-prompt latency of about 1.6–2.8 s. Most other large models took about 15–20 s per call, and 18 turns at that speed overruns the 240 s task timeout. GLM-5.3-flash timed out, and Nemotron-3.5-lightning returned empty arguments on forced calls.

**Caveat:** in the live M4 runs, Mistral took 20–96 s per call at a prompt of about 16k tokens. Latency, not model quality, is the weakest point of a run.

NVIDIA returns no cost, so spend comes from nominal `MODEL_PRICES`, or a chars÷4 estimate. It is not real billing. When the provider or key changes, use the project skill `.claude/skills/pick-factory-model/` (its `scripts/rank_models.py`) to re-rank the models before a run.

## 7. Windows adaptations

The spec assumes POSIX; this build runs on Windows 10:

- Process trees are killed through a Job Object (`backend/core/proc.py`), which also catches orphans.
- OpenCode is called through its native binary, not the `.ps1` shim. `OPENCODE_BIN` overrides it; the tests use `python tests/fakes/fake_opencode.py`.
- Prompts longer than 8000 characters go to OpenCode as `--file=`, because of the command-line length limit.
- `.factory\venv\Scripts\python.exe` is used for Python repos without their own venv.
- uvicorn runs on the default Proactor loop, without `--reload`.
- If the upstream rejects `stream_options.include_usage` with a 400, the proxy retries without it and estimates usage.

## 8. Build history

| Commit | Milestone |
| --- | --- |
| `1a9f618` | M1–M3: foundation and proxy, worker and git, scout and verifier |
| `b0366b0` | M4: plan, build, verify loop |
| `de338ca` | M5: deadline governor and change requests |
| `706a553` | M6: QA, gate, standards, telemetry, escalation |
| `c6ec1db` | M7: control room, run API, preflight |
| `487359f` … `2950417` | How-to-run guide, React control room, project switcher, operator controls (P0–P3), run history and per-model spend, budget scoping |
| `52858e7` | `pick-factory-model` project skill |

**Departure from the spec:** the spec lists "a built frontend toolchain for the control room" as out of scope. The control room was later rebuilt as a Vite and React app, which needs a one-time `npm run build`.

## 9. Verification status

- The test suite has about 211 tests across 14 files. It uses a fake OpenCode agent, respx for the upstream, and bare git remotes. The full suite takes about 8 minutes.
- Live runs on the fixture repos with the NVIDIA models: the Python fixture shipped 2 tasks, and the Node fixture shipped 2 tasks including a kill and `resume` mid-task. Both ended with commits on the bare remote, green tests and no orphan processes.
- **Not yet done:** the spec's final acceptance run. That run uses a real open-source full-stack repo, a change request injected around the midpoint, and a 75-minute freeze, and must end hands-off with a green HEAD, every token covered, accurate telemetry and recorded spend. The "Failure modes to handle" table in the spec has not been checked item by item against the M5–M7 code.

## 10. Repository layout

```
backend/            FastAPI app, orchestrator, stages, proxy, adapters, prompts
frontend/           React control room (build output in frontend/dist, served at /)
scripts/            probe_models.py
skills/             Standards pack for the event (_sample_pack shows the format)
tests/              pytest suite; fixtures/ (py_app, node_app); fakes/fake_opencode.py
.claude/skills/     Project skills: pick-factory-model, multica-style-ui
run_factory.py      CLI entry point
HOW_TO_RUN.md       Operator guide
Docs/               This context file
```
