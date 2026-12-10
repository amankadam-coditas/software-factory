# ForgeLine — Build specification

Dec 10, 2026 · @Aman

ForgeLine is an autonomous software factory: given a feature request and an unfamiliar Git repository, it reads the repo, writes a spec, splits the work into tasks, implements each task with a headless coding agent, verifies every change with the repo's real test suite, writes its own extra tests, checks organization standards, absorbs a change request mid-run, pushes green commits, and reports progress to a telemetry endpoint, with no human editing code.

## How to use this spec

- Build in the order given under **Build milestones**. Each milestone ends with acceptance checks; do not start the next one until they pass.
- Each module section gives its path, responsibility, public interface and required tests. Signatures are the contract between modules; internal helpers are up to you.
- The **Invariants** section overrides everything else. If a module design would break an invariant, change the design.
- Values marked *event-provided* (provider URL, API key, model IDs, telemetry URL and schema, standards pack, change-request channel, target branch) are unknown at build time. They must come only from `.env` or the three files in `backend/adapters/`, so no core code changes when they arrive.
- Write unit tests under `tests/` with pytest. Integration tests run against small fixture repos created in `tests/fixtures/` (one Python repo with pytest, one Node repo with vitest or jest).

## Tech stack

| Concern | Choice |
| --- | --- |
| Language | Python 3.11+ |
| Server | FastAPI + uvicorn, single process, single port (default 8000) |
| HTTP client | httpx (async, streaming) |
| Models and config | Pydantic v2, pydantic-settings |
| Coding agent | OpenCode CLI, headless (`opencode run --format json`), version pinned |
| LLM access | Any OpenAI-compatible provider (OpenRouter by default), open-weight models only |
| Git | `git` CLI via `asyncio.create_subprocess_exec` |
| UI | One static `index.html` with vanilla JS and `EventSource`, no build step |
| Terminal output | rich |
| Tests | pytest, pytest-asyncio, respx for HTTP mocking |

## Operating constraints

- **Runtime models are open-weight only**, reached through one OpenAI-compatible endpoint with a credit-limited key. The factory must never call a proprietary model.
- **Runs locally** on one machine. No cloud infrastructure.
- **Hands-off**: once launched on the target repo, no human edits code. Any human input (answering an escalation, relaying a change request, restarting) is logged and reported.
- **Time-boxed**: a run has roughly 60–90 minutes before a hard code freeze. The last commit pushed before the freeze is the result.
- **Unknown target**: the repo, its stack and its test framework are revealed only at run time. Python and JavaScript/TypeScript (including full-stack Python backend + React frontend) must work; other stacks are best effort.
- **Change request mid-run**: a second requirement arrives while the factory is working and must be absorbed without human coding.

## Trade-off priorities

When two goals conflict, the higher one wins.

1. The feature works and passes both the existing tests and unseen tests written against the feature request.
2. The output follows the provided organization standards (auth layer, UI component library, brand rules) and the run follows a complete SDLC.
3. Zero or minimal human intervention, including absorbing the change request.
4. Clear stage responsibilities with file-based handoffs.
5. The factory tests and inspects its own work before shipping.
6. The factory reads and understands the repo before writing code.
7. Low token spend and short wall-clock time.
8. Progress reporting, quality gates and an operator interface.

## Invariants

Every module must uphold these. Tests in the relevant modules must prove them.

1. **Always shippable.** The target branch's pushed HEAD is green at all times. A change is committed only after verification passes, and pushed immediately after commit. A change that cannot pass is rolled back.
2. **Exit codes decide.** Pass or fail comes only from process exit codes and parsed per-test results. Text produced by a model is never treated as verification.
3. **Verbatim contracts.** Every identifier in the feature request or a change request (paths, function, class, field and component names, status codes, flags, error strings) is used character for character. The final gate checks each one is present in the delivered change.
4. **Original tests are immutable.** No file that was a test file at `base_commit_sha` may be modified or deleted. Tests created by the factory are tracked separately and may be changed when a change request alters behaviour.
5. **The deadline wins.** All stages obey the deadline governor. When time is short, ship less, never ship red.
6. **Scope fence.** Only change what the feature needs. No unrelated refactors, renames, reformatting or dependency upgrades.
7. **No silent human input.** Every human action that affects the run is recorded as a typed event and reported in telemetry.
8. **Factory files never pollute the repo.** Working files live in `.factory/` inside the target repo, excluded through `.git/info/exclude`. The repo's `.gitignore` is never modified.
9. **Bounded everything.** Every subprocess, retry loop, model session and wait has a hard limit from config. Nothing can hang the run.

## Architecture

One FastAPI process hosts the orchestrator, an OpenAI-compatible LLM proxy and the adapters. OpenCode is the only component that edits code; it runs as a subprocess per task and reaches the model only through the proxy. The git manager, not the coding agent, commits, pushes and rolls back.

&#91;embedded content: ForgeLine architecture · one Python process, one OpenCode worker per task\]

### Repository layout

```text
forgeline/
├── pyproject.toml
├── .env.example
├── run_factory.py                # CLI entrypoint (see CLI module)
├── scripts/
│   └── probe_models.py
├── skills/                       # standards pack is dropped here (event-provided)
├── backend/
│   ├── app.py                    # FastAPI app: REST, SSE, /v1 proxy routes, static UI
│   ├── config.py                 # Settings (pydantic-settings)
│   ├── models.py                 # Pydantic models shared across modules
│   ├── state_store.py            # RunState persistence + event bus
│   ├── proxy/
│   │   ├── llm_proxy.py
│   │   └── ledger.py
│   ├── core/
│   │   ├── orchestrator.py
│   │   ├── deadline.py
│   │   ├── opencode_runner.py
│   │   ├── git_manager.py
│   │   ├── scout.py
│   │   ├── verifier.py
│   │   ├── test_results.py       # JUnit / jest / vitest result parsers
│   │   ├── contract_tokens.py
│   │   ├── planner.py            # initial plan + delta plan
│   │   ├── builder.py            # one task: prompt, run, diff guard
│   │   ├── qa_agent.py
│   │   ├── gate.py
│   │   └── escalation.py
│   ├── adapters/                 # the only code that changes for event-provided inputs
│   │   ├── telemetry.py
│   │   ├── change_request.py
│   │   └── skills.py
│   └── prompts/
│       ├── plan.md
│       ├── delta_plan.md
│       ├── build_task.md
│       ├── fix_task.md
│       ├── qa_author.md
│       └── compliance_review.md
├── frontend/
│   └── index.html
└── tests/
    ├── fixtures/                 # tiny Python and Node repos with test suites
    └── test_*.py
```

## Run lifecycle

A run is a persistent state machine. `RunState` is written to `.factory/state.json` after every transition, so `run_factory.py resume` continues from the last checkpoint.

### Stages

| Stage | Does | Next on success | Next on failure |
| --- | --- | --- | --- |
| `SCOUT` | Git setup, install, per-test baseline, repo map | `PLAN` | Tier-3 escalation if install and baseline both fail |
| `PLAN` | Contract tokens, spec, task list | `BUILD` | One repair retry, then escalation |
| `BUILD` | Run the next pending task through the coding agent; diff guard | `VERIFY` | Rollback, mark task for replan |
| `VERIFY` | Targeted or full tests, regression guard; commit and push on pass | `BUILD` (more tasks) or `QA` (none left) | Fix retry → rollback → replan once → skip task |
| `QA` | Independent tests for the acceptance criteria | `GATE` | Drop failing QA tests, continue |
| `GATE` | Full suite, contract coverage, standards checks, review | `LISTEN` | One fix task if time allows, else ship what is green |
| `LISTEN` | Heartbeats; wait for a change request | `PLAN` (delta) when a CR arrives | — |

Cross-cutting rules:

- Before starting `BUILD` for any task, the orchestrator drains the change-request queue. A pending CR moves the run to `PLAN` in delta mode.
- Every stage asks the deadline governor whether it may start. A refusal moves the run to `LISTEN` with HEAD already green and pushed.
- A Tier-3 escalation moves the run to `WAITING_FOR_HUMAN` until answered or timed out, then back to the stage that raised it.

### Deadline phases

The governor computes the phase from `CODE_FREEZE_AT − SAFETY_MARGIN_MIN` and the current time.

| Phase | Starts at (minutes before freeze) | Allowed work |
| --- | --- | --- |
| `NORMAL` | run start | Everything |
| `LEAN` | 25 | No LLM compliance review; one QA pass; `MAX_FIX_RETRIES` treated as 1 |
| `WRAP_UP` | 15 | No new task starts; a running task may finish within its timeout |
| `LOCKDOWN` | 8 | Kill any worker, reset to last green commit, confirm push, send final telemetry |

If `CR_EXPECTED=true` and no CR has arrived, optional work (QA extras, compliance fixes) is refused once less than `RESERVE_FOR_CR_MIN` minutes remain before `WRAP_UP`.

## Module specs: foundation

### `backend/config.py`, `backend/models.py`

`Settings` (pydantic-settings) loads every key listed under **Data contracts → Environment**, with the defaults shown there. `models.py` holds the shared Pydantic models: `RunState`, `Stage`, `DeadlinePhase`, `Task`, `TaskStatus`, `Plan`, `Spec`, `ContractToken`, `TestRun`, `TestResult`, `ChangeRequest`, `Escalation`, `Event`, `LedgerEntry`, `TelemetrySnapshot`. Field definitions are under **Data contracts**.

### `backend/state_store.py`

Persists run state and fans out events to the UI and telemetry.

```python
class StateStore:
    def __init__(self, factory_dir: Path) -> None: ...
    def load(self) -> RunState | None: ...
    def save(self, state: RunState) -> None: ...        # atomic: write tmp, fsync, rename
    async def emit(self, event: Event) -> None: ...     # append to events.jsonl, broadcast
    def subscribe(self) -> AsyncIterator[Event]: ...     # one queue per SSE client
```

Tests: save/load round-trip; a crash between tmp write and rename leaves the previous state readable; two subscribers both receive an emitted event.

### `backend/proxy/llm_proxy.py`, `backend/proxy/ledger.py`

An OpenAI-compatible endpoint that every model call goes through, so the factory can attribute, cap, meter and fail over calls.

```python
router = APIRouter(prefix="/v1")      # POST /v1/chat/completions, GET /v1/models

class KeyRegistry:
    def issue(self, task_id: str, stage: str, tier: Literal["coding", "fast"],
              optional: bool = False) -> str: ...   # returns "fl-<task_id>-<nonce>"
    def revoke(self, key: str) -> None: ...
    def lookup(self, key: str) -> KeyInfo | None: ...

class Ledger:
    def record(self, entry: LedgerEntry) -> None: ...  # append to .factory/ledger.jsonl
    def totals(self) -> LedgerTotals: ...
    def task_usage(self, task_id: str) -> TaskUsage: ...
```

Behaviour:

- Authenticate by bearer key through `KeyRegistry`; unknown or revoked keys get 401.
- Map the requested model `coding` or `fast` to an upstream model ID. Each task key is pinned to one upstream model for its lifetime; the pin is chosen when the key's first request is made.
- Forward to `UPSTREAM_BASE_URL` with `UPSTREAM_API_KEY` and `UPSTREAM_EXTRA_HEADERS`. Support `stream: true` (pass SSE chunks through unchanged) and `stream: false`. For streaming requests, add `stream_options: {"include_usage": true}`.
- **Failover before first byte only**: on connect error or status 429/502/503/504 before any response body, retry with jittered backoff up to `MAX_RETRIES_BEFORE_FALLBACK`, then move to the next model in the chain and re-pin the key. After the first chunk is sent, upstream errors are passed through as-is.
- **Throttle**: when `UPSTREAM_RPM > 0`, a global token bucket limits upstream requests per minute; requests wait in queue rather than fail.
- **Caps**: before forwarding, check the key's task turn count and token total against `MAX_TURNS_PER_TASK` and `MAX_TOKENS_PER_TASK`. On breach return HTTP 400 with an OpenAI-style error body `{"error": {"code": "forgeline_budget_exhausted", ...}}` and emit a `budget_exhausted` event.
- **Credit reserve**: once ledger spend reaches `MAX_RUN_BUDGET_USD − RESERVE_FOR_CR_USD`, reject keys issued with `optional=True` the same way. Once spend reaches `MAX_RUN_BUDGET_USD`, reject all keys except those for CR tasks.
- **Metering**: record prompt, completion and cached tokens from `usage`; use `usage.cost` when present, else `MODEL_PRICES` from config, else estimate tokens as characters ÷ 4. Emit an `llm_call` event per request (task, stage, model, tokens, cost, latency, status).

Tests (respx-mocked upstream): streaming pass-through is byte-identical; usage captured from the final chunk; 429 then 200 retries the same model; repeated 503 fails over and re-pins; an error after the first chunk is not retried; turn cap returns the sentinel error; optional keys rejected after the reserve threshold; throttle spaces requests at the configured rate.

### `backend/core/opencode_runner.py`

Runs one headless OpenCode session.

```python
@dataclass
class AgentResult:
    exit_code: int
    timed_out: bool
    budget_exhausted: bool
    session_id: str | None
    final_text: str              # concatenated text events of the last step
    events: list[dict]
    duration_s: float

async def run_agent(prompt: str, *, agent: Literal["plan", "build"],
                    tier: Literal["coding", "fast"], repo: Path, task_id: str,
                    stage: str, timeout_s: int, optional: bool = False,
                    session_id: str | None = None) -> AgentResult: ...
```

Behaviour:

- Issue a proxy key for the task; revoke it when the run ends.
- Write a per-call `opencode.json` into a fresh `XDG_CONFIG_HOME` with a provider `factory-proxy` (`npm: @ai-sdk/openai-compatible`, `baseURL: http://127.0.0.1:<port>/v1`, the issued key, models `coding` and `fast`) and `"permission": {"edit": "allow", "bash": "allow", "webfetch": "deny"}`. Use a fresh `XDG_STATE_HOME`; share one `XDG_DATA_HOME` and `XDG_CACHE_HOME` across calls.
- Command: `opencode run --format json --agent <agent> -m factory-proxy/<tier> [--session <id>] <prompt>`, plus the non-interactive permission flag if the pinned OpenCode version requires one (check `opencode run --help` once at startup and store the result). `cwd` is the target repo. Pass the prompt as an argument, or as a file attachment if longer than `PROMPT_ARG_MAX_CHARS`.
- Start the process in a new process group. Stream stdout NDJSON lines; emit an `agent_event` per line; capture `sessionID`. On timeout send SIGTERM to the group, wait 5 s, then SIGKILL.
- Set `budget_exhausted` if an `error` event carries `forgeline_budget_exhausted`.

Tests: against a fake `opencode` script on PATH that prints NDJSON and sleeps — parses events and session ID; timeout kills the whole group including children; config file contains the issued key.

### `backend/core/git_manager.py`

All Git operations on the target repo.

```python
class GitManager:
    def __init__(self, repo: Path, remote: str, branch: str) -> None: ...
    async def setup(self) -> str: ...                  # returns base_commit_sha
    async def head(self) -> str: ...
    async def changed_files(self, since: str) -> list[str]: ...   # committed + working tree
    async def diff(self, since: str) -> str: ...
    async def commit(self, message: str) -> str: ...   # git add -A, commit, return sha
    async def push(self) -> None: ...                  # 3 attempts, then raise PushFailed
    async def reset_hard(self, sha: str) -> None: ...  # reset --hard + clean -fd
    def is_original_test(self, path: str) -> bool: ...
    def register_factory_test(self, path: str) -> None: ...
    def is_factory_test(self, path: str) -> bool: ...
```

Behaviour:

- `setup`: check out `TARGET_BRANCH`, record `base_commit_sha`, append `.factory/` to `.git/info/exclude`, verify push access with `git push --dry-run`, and snapshot the set of test files at base (paths matching test-directory and test-file patterns for Python and JS).
- Factory tests persist in `.factory/factory_tests.json`.
- Commit author is `ForgeLine <forgeline@localhost>`; messages follow `feat(factory): [T-02] <title>` or `test(factory): ...`.
- Every commit and push emits an event.

Tests on a temporary repo with a bare remote: setup excludes `.factory/`; commit then push lands on the remote; `reset_hard` removes untracked files but keeps `.factory/`; original-test detection for `tests/test_x.py`, `src/foo.test.ts`, `__tests__/a.js`.

## Module specs: stages

### `backend/core/scout.py`

Deterministic repo analysis and environment setup. Uses no model calls.

```python
async def scout(repo: Path, git: GitManager, settings: Settings) -> ScoutResult: ...

class ScoutResult(BaseModel):
    stacks: list[StackInfo]           # one per package root (monorepo aware)
    install_ok: bool
    baseline: TestRun
    known_failing: set[str]           # test IDs failing or erroring at baseline
    env_blocked: set[str]             # test IDs needing unavailable services
    full_suite_seconds: float
    test_strategy: Literal["full", "targeted"]

class StackInfo(BaseModel):
    root: str
    language: Literal["python", "node", "other"]
    install_cmd: list[str] | None
    test_cmd: list[str] | None        # with per-test result reporter flags added
    lint_cmd: list[str] | None
    typecheck_cmd: list[str] | None
    build_cmd: list[str] | None
```

Behaviour:

1. Walk the tree honouring `.gitignore`; skip `node_modules`, virtualenvs, `dist`, `build`, lockfiles, binaries.
2. Detect stacks and commands from `pyproject.toml`, `setup.cfg`, `requirements*.txt`, `tox.ini`, `noxfile.py`, `Makefile`, `package.json` scripts and package manager lockfile, and `.github/workflows/*.yml` run steps.
3. Install each stack with `INSTALL_TIMEOUT_SEC`. Python: create `.factory/venv` unless the repo has its own, then try the CI install step, `pip install -e ".[test]"`, `pip install -e .`, `pip install -r requirements*.txt`. Node: `npm ci`, then `npm install` (or the detected pnpm/yarn equivalent).
4. If `docker-compose*.yml` exists and docker is available, start its services. Run the baseline. Tests failing with connection-refused errors to known service ports go into `env_blocked`.
5. Run the full baseline once with per-test reporting, recording duration. Choose `test_strategy = "full"` if it took at most `FULL_SUITE_MAX_SEC`, else `"targeted"`.
6. Write `.factory/REPO_MAP.md`: directory tree (depth-limited), detected commands, baseline counts, a symbol map capped at `SYMBOL_MAP_MAX_TOKENS` (Python via `ast`; JS/TS via regex for exports, classes, functions, routes), and exemplar paths (one route or handler, one UI component, one test file, the auth module if found). Write `.factory/baseline.json`.

Tests: on each fixture repo, detects the right commands, installs, and produces per-test baseline results; a fixture with one deliberately failing test puts it in `known_failing`.

### `backend/core/test_results.py`, `backend/core/verifier.py`

Runs checks and judges them against the baseline.

```python
def parse_junit(xml_path: Path) -> list[TestResult]: ...
def parse_jest_json(path: Path) -> list[TestResult]: ...     # jest and vitest JSON

async def run_tests(stack: StackInfo, *, targets: list[str] | None,
                    timeout_s: int) -> TestRun: ...

async def verify(task: Task | None, scout: ScoutResult, git: GitManager,
                 *, full: bool) -> Verdict: ...

class Verdict(BaseModel):
    passed: bool
    regressions: list[str]            # baseline-passing tests now failing
    new_failures: list[str]           # failing tests among task test_targets
    touched_original_tests: list[str]
    lint_ok: bool
    typecheck_ok: bool
    error_excerpt: str                # <= ERROR_EXCERPT_MAX_LINES lines
    run: TestRun
```

Behaviour:

- Python: run pytest with `--junitxml=.factory/results/<id>.xml -p no:cacheprovider`. Node: jest `--json --outputFile`, vitest `--reporter=json --outputFile`. If no structured output is available, fall back to the exit code and a summary-line regex, and mark the run `coarse=True`.
- `targets` are file paths or node IDs from `task.test_targets` plus test files the task touched. `full=True` runs the whole suite.
- Lint and typecheck run only on changed files when the tool supports file arguments; a lint failure on a line the task did not touch does not fail the verdict.
- `passed` requires: no regressions (ignoring `known_failing` and `env_blocked`), no new failures, no touched original tests, typecheck OK.
- `error_excerpt` keeps the first failing test's assertion message, stack frames inside the repo, and the summary line.

Tests: parsers on sample JUnit and jest/vitest JSON files; a regression is detected by test ID even when total pass count rises; a known-failing test does not fail the verdict; editing an original test file fails the verdict.

### `backend/core/contract_tokens.py`

Extracts identifiers that must appear verbatim.

```python
def extract(text: str) -> list[ContractToken]: ...
def coverage(tokens: list[ContractToken], diff: str, repo: Path,
             changed_files: list[str]) -> CoverageReport: ...
```

- `extract` collects backticked spans, quoted strings, URL paths (`/api/...`), HTTP verb + path pairs, snake\_case, camelCase and PascalCase identifiers, `--flags`, three-digit status codes next to HTTP words, and `ALL_CAPS` constants. It drops common English words and duplicates. Each token records its kind and source (`feature` or `cr-<n>`).
- `coverage` reports each token as present if it appears in the diff's added lines or in any changed file.

Tests: a sample feature request yields the expected token set; coverage marks a token missing when absent.

### `backend/core/planner.py`

Turns the request into a spec and a task list using OpenCode's read-only `plan` agent.

```python
async def plan(feature: str, scout: ScoutResult, standards: CompiledStandards,
               settings: Settings) -> Plan: ...
async def delta_plan(cr: ChangeRequest, state: RunState,
                     standards: CompiledStandards) -> Plan: ...
```

Behaviour:

- Extract contract tokens first and save `.factory/CONTRACT_TOKENS.json`.
- Render `prompts/plan.md` with the feature request, tokens, `REPO_MAP.md`, compiled standards rules and the JSON schema of `PlanOutput`. Run `run_agent(agent="plan", tier="coding")`. Extract the last JSON object from `final_text`.
- Validate with Pydantic. On failure, re-run once in the same session with the validation errors. Reject plans where a contract token is absent from `spec.contracts`, where a task has no `test_targets`, or where task count is outside 2–6.
- Write `INCEPTION_SPEC.md` (scope in/out, numbered Given/When/Then criteria, contracts, standards matrix), `TASKS.json` and `ASSUMPTIONS.md`.
- If the standards pack declares a dependency, insert a `kind="dependency"` task first.
- `delta_plan` uses `prompts/delta_plan.md` with the current spec, `git log --stat base..HEAD`, `TASKS.json`, CR tokens and CR text. It returns an updated spec, tasks to cancel, new tasks (`origin="cr-<n>"`) and factory test files whose expectations must change. Completed commits are never reverted by the planner itself.

Tests (model mocked through a fake proxy upstream): valid output writes all artifacts; output missing a token is rejected and repaired; delta plan cancels pending tasks and appends new ones.

### `backend/core/builder.py`

Executes one task.

```python
async def build_task(task: Task, state: RunState, *, fix_context: str | None = None,
                     session_id: str | None = None) -> BuildOutcome: ...

class BuildOutcome(BaseModel):
    agent: AgentResult
    diff_ok: bool
    diff_violations: list[str]
    changed_files: list[str]
```

Behaviour:

- Render `prompts/build_task.md` (or `fix_task.md` when `fix_context` is set) with: a three-line goal, the task JSON, the acceptance criteria and contracts the task references (inlined in full), the task's standards rules, a one-line summary per completed task, and the hard rules (scope fence, exact identifiers, never edit original tests).
- Run `run_agent(agent="build", tier="coding", timeout_s=TASK_TIMEOUT_SEC)`; fixes reuse `session_id`.
- **Diff guard** violations: no files changed; an original test file changed; a lockfile or dependency manifest changed in a non-dependency task; files changed outside `target_files` beyond `DIFF_TOLERANCE_FILES`; any file under `.github/` changed.

Tests: diff guard catches each violation type on a temp repo.

### `backend/core/qa_agent.py`

Writes independent tests from the spec only.

```python
async def run_qa(state: RunState) -> QAReport: ...
```

Behaviour:

- New OpenCode session with only `INCEPTION_SPEC.md`, contract tokens, the test conventions section of `REPO_MAP.md` and the list of changed files. No builder history.
- Tests go into new files named `test_forgeline_<slug>` (Python) or `<slug>.forgeline.test.<ext>` (JS) next to the repo's existing tests; each path is registered as a factory test.
- Run the new tests. For each failure: if the test asserts something that contradicts the spec's contracts or the request text, QA fixes the test (one attempt); otherwise one builder fix task gets the failure. After that cycle, delete any still-failing QA test and log it.
- Run the verifier on the whole set; commit (`test(factory): ...`) and push only if green. Write `.factory/QA_REPORT.json`.

Tests: a failing QA test is removed rather than committed; QA files are registered as factory tests.

### `backend/core/gate.py`

Final checks before the run is considered done.

```python
async def final_gate(state: RunState) -> GateReport: ...
```

In order:

1. Full suite verdict against the baseline.
2. Contract coverage over `git diff base..HEAD`. Missing tokens create one targeted builder task if the governor allows.
3. Deterministic standards checks from `skills.py` on the diff.
4. Scan added lines for secrets (key-like strings), debug statements (`print(`, `console.log`, `breakpoint()`, `debugger`), focused tests (`.only(`, `fit(`), and TODO markers left by the agent.
5. If the governor allows and the reserve permits: LLM review with `prompts/compliance_review.md` on the diff and standards rules, returning items with `severity` `BLOCKER` or `WARNING`. Only blockers get one fix task; a fix that fails verification is rolled back.
6. Write `.factory/COMPLIANCE_REPORT.json`, ensure HEAD is pushed, emit telemetry.

Tests: missing token is reported; a `console.log` added by the diff is flagged; warnings never trigger fixes.

## Module specs: control

### `backend/core/orchestrator.py`

Drives the state machine described under **Run lifecycle**.

```python
class Orchestrator:
    def __init__(self, settings: Settings, store: StateStore, git: GitManager,
                 governor: DeadlineGovernor, crs: ChangeRequestQueue,
                 escalations: EscalationManager, telemetry: TelemetryReporter) -> None: ...
    async def run(self, feature: str) -> None: ...      # new run
    async def resume(self) -> None: ...                 # continue from state.json
    async def shutdown(self) -> None: ...               # graceful stop, final telemetry
```

Task loop (per pending task in dependency order):

1. Drain CR queue; if a CR is pending, run `delta_plan` and restart the loop.
2. Ask `governor.may_start("task")`; stop the loop if refused.
3. Record `task_base_sha = git.head()`; set status `RUNNING`.
4. `build_task`. On diff-guard violation, treat as a verification failure with the violations as the error excerpt.
5. `verify(task, full = scout.test_strategy == "full")`.
6. Pass → `commit`, `push`, status `DONE`, emit events.
7. Fail → up to `MAX_FIX_RETRIES` fix builds in the same session with `error_excerpt`, re-verifying each time. Still failing → `reset_hard(task_base_sha)`, status `NEEDS_REPLAN`, one `delta_plan` call scoped to that task (it may split it). Still failing → `SKIPPED`, continue with the next task. Dependents of a skipped task are skipped too.
8. A `budget_exhausted` or timed-out agent result counts as a failure.

After the loop: `QA` then `GATE` then `LISTEN`, each gated by the governor. On `LOCKDOWN`, cancel the running agent, `reset_hard` to the last pushed green commit, confirm it is pushed, send final telemetry.

Tests (with a scripted fake agent that writes predetermined file changes): a three-task run ends with three pushed commits; a task that always fails is rolled back and skipped while later independent tasks still ship; a simulated crash mid-task resumes correctly from `state.json`.

### `backend/core/deadline.py`

```python
class DeadlineGovernor:
    def __init__(self, freeze_at: datetime, safety_margin_min: int,
                 reserve_for_cr_min: int, cr_expected: bool, clock: Callable[[], datetime]) -> None: ...
    def phase(self) -> DeadlinePhase: ...
    def seconds_to_freeze(self) -> int: ...
    def may_start(self, work: Literal["task", "qa", "qa_extra", "compliance_review",
                                      "compliance_fix", "cr_task"]) -> bool: ...
    def max_fix_retries(self, configured: int) -> int: ...
    def note_cr_received(self) -> None: ...
```

Rules follow the **Deadline phases** table. `cr_task` is allowed until `WRAP_UP`. A background task emits a `phase_changed` event on each transition and triggers lockdown handling in the orchestrator.

Tests with an injected clock: phase boundaries at 25/15/8 minutes; optional work refused inside the CR reserve window; `cr_task` allowed in `LEAN`.

### `backend/adapters/change_request.py`

Collects change requests from every channel into one queue.

```python
class ChangeRequestQueue:
    async def submit(self, text: str, channel: Literal["http", "inbox", "poller"],
                     operator_relayed: bool) -> ChangeRequest: ...
    def pending(self) -> list[ChangeRequest]: ...
    def mark_absorbed(self, cr_id: str) -> None: ...
    async def watch_inbox(self, inbox: Path) -> None: ...   # polls every 2 s
    async def poll(self) -> None: ...                       # optional, event-provided source
```

Behaviour:

- Inbox: any new `.md` or `.txt` file in `.factory/inbox/` becomes a CR (`operator_relayed=True`); processed files move to `.factory/inbox/processed/`.
- HTTP: `POST /api/change-request` with `{"text": ..., "operator_relayed": true}`.
- Poller: a stub function `fetch_change_requests() -> list[str]` to be filled when the delivery method is known; disabled unless `CR_POLL_URL` is set.
- Duplicate text (normalized) is ignored.
- Interruption: if a task is running when a CR arrives and it started less than `CR_INTERRUPT_WINDOW_SEC` (default 60) ago, the orchestrator cancels it and resets to `task_base_sha`; otherwise the task finishes first. In `LISTEN` the CR starts delta planning immediately.
- Emits `cr_received` and `cr_absorbed` events; `operator_relayed` CRs are counted separately in telemetry.

Tests: inbox file becomes a CR and is moved; duplicate ignored; early CR cancels a running task (fake agent), late CR waits.

### `backend/core/escalation.py`

```python
class EscalationManager:
    async def raise_(self, question: str, proposed_default: str,
                     context: dict) -> EscalationResult: ...
    def answer(self, escalation_id: str, response: str) -> None: ...   # called by HTTP API
```

Behaviour:

- Only these conditions may raise: install and baseline both failed; planner output invalid after repair; push failed after retries; a missing secret or credential that the feature needs.
- In `DARK_FACTORY_MODE`, apply `proposed_default` immediately. Otherwise set stage `WAITING_FOR_HUMAN`, emit `escalation_requested`, wait up to `ESCALATION_TIMEOUT_SEC`.
- Timeout or dark mode → `auto_resolved=True`, append `[AUTO-RESOLVED]` entry to `ASSUMPTIONS.md`, `human_interventions` unchanged.
- Human answer → `human_interventions += 1`, emit `human_input` event, append the answer to `ASSUMPTIONS.md`.

Tests: dark mode never waits; timeout resolves to default; an answer increments the counter.

## Module specs: interfaces

### `backend/adapters/skills.py`

Compiles the standards pack in `skills/` into things the pipeline can enforce. The pack's format is event-provided; build the loader for Markdown files (one or more `.md` files, optionally with YAML front matter) and keep the compiled output format stable.

```python
class StandardsRule(BaseModel):
    id: str                     # "auth-01"
    area: Literal["auth", "ui", "brand", "testing", "api", "general"]
    text: str                   # one imperative sentence for prompts
    applies_to: list[str]       # glob patterns of files the rule concerns

class CompiledStandards(BaseModel):
    rules: list[StandardsRule]
    dependencies: list[DependencySpec]   # packages to install (pip/npm/git/tarball)
    summary: str                         # <= 400 tokens for planner prompts

def load_standards(skills_dir: Path) -> CompiledStandards: ...
def rules_for(files: list[str], standards: CompiledStandards) -> list[StandardsRule]: ...

Check = Callable[[str, Path], list[Finding]]   # (diff, repo) -> findings
CHECKS: list[Check] = []                       # deterministic checks registry
def run_checks(diff: str, repo: Path) -> list[Finding]: ...
```

Behaviour:

- `load_standards` reads rules from a `forgeline_rules.yaml` in `skills/` if present (hand-written on the day); otherwise it derives rules from Markdown headings and bullet lists, one rule per imperative bullet, area inferred from keywords.
- `CHECKS` ships with examples, each disabled unless its config is set: new Python route handlers must declare an auth dependency named in `AUTH_DEPENDENCY_NAME`; new JSX must not use raw `<button>`/`<input>`/`<select>` when `UI_LIBRARY_IMPORT` is set; new CSS/JSX must not contain hex colours when `BRAND_TOKENS_ONLY=true`.
- Each `Finding` has `rule_id`, `file`, `line`, `message`, `severity` (`BLOCKER` or `WARNING`).

Tests: a sample pack compiles to rules; `rules_for` filters by glob; each example check fires on a crafted diff and stays silent on a clean one.

### `backend/adapters/telemetry.py`

```python
class TelemetryReporter:
    def snapshot(self, state: RunState) -> TelemetrySnapshot: ...
    def format_payload(self, snap: TelemetrySnapshot) -> dict: ...   # event-provided schema mapping
    async def send(self, reason: str) -> None: ...
    async def run_heartbeat(self) -> None: ...      # every TELEMETRY_INTERVAL_SEC
```

Behaviour:

- Send on the interval and immediately on: stage change, deadline phase change, commit, push, task status change, CR received or absorbed, escalation, human input, run end.
- POST JSON to `TELEMETRY_URL` with `TELEMETRY_API_KEY` as a bearer header when set; 10 s timeout.
- On failure, append to `.factory/telemetry_outbox.jsonl` and retry from the outbox on the next send. Exceptions never propagate.
- Emit `telemetry_sent` events with status code so the UI can show the last ping.

Tests: payload contains every snapshot field; a failing endpoint fills the outbox and a later success drains it; exceptions are swallowed.

### `backend/app.py` (HTTP API)

| Method and path | Purpose |
| --- | --- |
| `POST /v1/chat/completions`, `GET /v1/models` | LLM proxy |
| `GET /api/state` | Current `RunState` as JSON |
| `GET /api/events` | SSE stream of `Event` objects, last 200 replayed on connect |
| `GET /api/artifacts/{name}` | Contents of a file in `.factory/` (allow-listed names only) |
| `GET /api/diff` | `git diff base..HEAD` |
| `POST /api/change-request` | Submit a CR |
| `POST /api/escalations/{id}/answer` | Answer an escalation |
| `POST /api/run` | Start a run `{repo, feature}` if none is active |
| `GET /` | `frontend/index.html` |

The server binds to `127.0.0.1` only. The orchestrator runs as a background asyncio task inside the same process.

### `frontend/index.html`

One file, vanilla JS, no external dependencies. Connects to `/api/events` and fetches `/api/state` on load. Shows:

- Header: stage, deadline phase, countdown to freeze, human interventions, last telemetry ping (age and status).
- Tasks: id, title, status, retries, commit SHA, pushed flag.
- Tests: baseline passed, current passed and failed, regressions, QA tests added.
- Spend: tokens, cost, budget bar with the CR reserve marked, failover count.
- Live log: the last 100 `llm_call` and `agent_event` entries.
- Artifacts: buttons to view the spec, assumptions, QA report, compliance report and diff.
- Controls: change-request text box; escalation card with question, proposed default, countdown and answer box when one is open.

### `run_factory.py` (CLI)

| Command | Behaviour |
| --- | --- |
| `serve` | Start the server only (UI, proxy, API) |
| `run --repo PATH --feature FILE [--dark]` | Start the server and a new run |
| `resume --repo PATH` | Continue from `.factory/state.json` |
| `cr --repo PATH --text TEXT` or `--file FILE` | Drop a CR into the inbox |
| `probe` | Run `scripts/probe_models.py` |
| `preflight --repo PATH` | Run the checks below and print a pass/fail table; exit non-zero on any fail |

`preflight` checks: every configured model passes the probe; push dry-run to `TARGET_BRANCH` succeeds; `CODE_FREEZE_AT` is in the future and timezone-aware; telemetry endpoint returns 2xx to a test payload; `skills/` compiles; OpenCode version matches the pinned one and its cache is warm; budgets satisfy `RESERVE_FOR_CR_USD < MAX_RUN_BUDGET_USD`.

### `scripts/probe_models.py`

For `MODEL_CODING_PRIMARY`, each of `MODEL_CODING_FALLBACKS` and `MODEL_FAST`: send one chat request with a single tool `get_ping(msg: str)` and `tool_choice` requiring it. Report HTTP status, whether a valid tool call came back, latency, and tokens. If the provider exposes a key-info endpoint (OpenRouter `GET /api/v1/key`), print the key's remaining credit and rate limits. Print a table; exit non-zero if the primary model fails.

## Data contracts

### Environment (`.env.example`)

Event-provided values are left blank.

```env
# Server
PROXY_PORT=8000
OPENCODE_VERSION=                     # pinned version string

# Upstream provider (event-provided)
UPSTREAM_BASE_URL=https://openrouter.ai/api/v1
UPSTREAM_API_KEY=
UPSTREAM_EXTRA_HEADERS={"HTTP-Referer":"https://forgeline.local","X-Title":"ForgeLine"}
UPSTREAM_RPM=0                        # 0 disables the throttle
MAX_RETRIES_BEFORE_FALLBACK=2

# Models (event-provided)
MODEL_CODING_PRIMARY=
MODEL_CODING_FALLBACKS=               # comma-separated
MODEL_FAST=
MODEL_PRICES={}                       # {"model-id": [usd_per_m_input, usd_per_m_output]}

# Budgets and limits
MAX_RUN_BUDGET_USD=2.50
RESERVE_FOR_CR_USD=0.50
MAX_TURNS_PER_TASK=18
MAX_TOKENS_PER_TASK=80000
TASK_TIMEOUT_SEC=240
MAX_FIX_RETRIES=2
PROMPT_ARG_MAX_CHARS=60000
DIFF_TOLERANCE_FILES=2
ERROR_EXCERPT_MAX_LINES=80
SYMBOL_MAP_MAX_TOKENS=2500

# Deadline
CODE_FREEZE_AT=                       # ISO 8601 with offset, e.g. 2026-12-12T15:30:00+05:30
SAFETY_MARGIN_MIN=5
RESERVE_FOR_CR_MIN=20
CR_EXPECTED=true
CR_INTERRUPT_WINDOW_SEC=60
CR_POLL_URL=

# Git
TARGET_BRANCH=main
GIT_REMOTE=origin
AUTO_PUSH=true

# Tests
INSTALL_TIMEOUT_SEC=300
FULL_SUITE_MAX_SEC=90

# Standards checks (event-provided)
AUTH_DEPENDENCY_NAME=
UI_LIBRARY_IMPORT=
BRAND_TOKENS_ONLY=false

# Telemetry (event-provided)
TELEMETRY_URL=
TELEMETRY_API_KEY=
TELEMETRY_INTERVAL_SEC=120

# Autonomy
DARK_FACTORY_MODE=true
ESCALATION_TIMEOUT_SEC=90
```

### Files in `.factory/`

| File | Written by | Read by |
| --- | --- | --- |
| `state.json` | state store | orchestrator, API |
| `events.jsonl` | state store | API (SSE replay) |
| `REPO_MAP.md` | scout | planner, QA |
| `baseline.json` | scout | verifier |
| `CONTRACT_TOKENS.json` | planner | builder, QA, gate |
| `INCEPTION_SPEC.md` | planner | builder, QA, gate |
| `TASKS.json` | planner, orchestrator | orchestrator, API, telemetry |
| `ASSUMPTIONS.md` | planner, escalation | operator, reviewers |
| `factory_tests.json` | git manager | verifier, delta planner |
| `QA_REPORT.json` | QA agent | gate, API |
| `COMPLIANCE_REPORT.json` | gate | API |
| `ledger.jsonl` | proxy | telemetry, API |
| `telemetry_outbox.jsonl` | telemetry | telemetry |
| `results/` | verifier | verifier |
| `inbox/`, `inbox/processed/` | operator, CR queue | CR queue |
| `venv/` | scout (Python repos without their own venv) | verifier |

### Core models

```python
class Task(BaseModel):
    id: str                               # "T-01"
    title: str
    description: str
    kind: Literal["feature", "dependency", "test"] = "feature"
    origin: str = "initial"               # or "cr-1", "cr-2"...
    depends_on: list[str] = []
    target_files: list[str]
    contract_tokens: list[str]
    acceptance_ref: list[str]             # ["AC-1"]
    standards_rules: list[str]            # rule ids
    test_targets: list[str]
    status: Literal["PENDING", "RUNNING", "VERIFYING", "DONE", "NEEDS_REPLAN",
                    "SKIPPED", "CANCELLED"] = "PENDING"
    retries: int = 0
    model: str | None = None
    session_id: str | None = None
    base_sha: str | None = None
    commit_sha: str | None = None
    pushed: bool = False

class AcceptanceCriterion(BaseModel):
    id: str                               # "AC-1"
    given: str
    when: str
    then: str

class PlanOutput(BaseModel):              # what the plan agent must return as JSON
    feature_summary: str
    scope_in: list[str]
    scope_out: list[str]
    acceptance: list[AcceptanceCriterion]
    contracts: list[str]                  # each contains its tokens verbatim
    standards_matrix: list[str]           # rule ids that apply
    tasks: list[Task]
    assumptions: list[str]
    escalations: list[str] = []

class Event(BaseModel):
    ts: datetime
    type: str        # stage_changed, phase_changed, task_status, llm_call, agent_event,
                     # commit, push, test_run, cr_received, cr_absorbed,
                     # escalation_requested, human_input, budget_exhausted,
                     # telemetry_sent, error
    data: dict

class RunState(BaseModel):
    run_id: str
    repo: str
    feature: str
    stage: str
    started_at: datetime
    base_commit_sha: str | None
    last_pushed_sha: str | None
    tasks: list[Task] = []
    change_requests: list[ChangeRequest] = []
    human_interventions: int = 0
    auto_resolved_escalations: int = 0
```

### Telemetry snapshot

`format_payload` maps this to the event-provided schema; until that schema is known, send it as-is.

```python
class TelemetrySnapshot(BaseModel):
    run_id: str
    timestamp: str
    stage: str
    deadline_phase: str
    seconds_to_freeze: int
    active_model: str | None
    tasks_total: int
    tasks_done: int
    tasks_remaining: int
    tasks_skipped: int
    commits_count: int
    latest_commit_sha: str | None
    latest_pushed_sha: str | None
    tests_baseline_passed: int
    tests_current_passed: int
    tests_current_failed: int
    tests_regressions: int
    qa_tests_added: int
    tokens_prompt: int
    tokens_completion: int
    tokens_total: int
    estimated_cost_usd: float
    llm_calls: int
    failover_events: int
    human_interventions: int
    operator_relayed_crs: int
    change_requests_absorbed: int
    auto_resolved_escalations: int
```

## Prompt templates

Templates live in `backend/prompts/` as Markdown with `{{placeholders}}` filled by Jinja2. Keep each under \~1,500 tokens before inserted content. Every template must contain the items listed.

| Template | Inputs | Must instruct the model to |
| --- | --- | --- |
| `plan.md` | feature text, contract tokens, `REPO_MAP.md`, standards summary and rules, `PlanOutput` JSON schema | Explore the repo with read and search tools before deciding; reuse existing patterns and the exemplar files; copy every contract token verbatim into `contracts`; produce 2–6 tasks of 1–4 files each, smallest working slice first; give every task `test_targets` that follow the repo's test conventions; put reversible guesses in `assumptions`; use `escalations` only for blocking contradictions or missing secrets; end with exactly one JSON object matching the schema |
| `delta_plan.md` | current spec, `git log --stat`, `TASKS.json`, CR text, CR tokens, factory test list | Same output schema; keep completed work unless the CR contradicts it; cancel obsolete pending tasks; add tasks with `origin` set; list factory tests whose expectations change; never touch original repo tests |
| `build_task.md` | goal, task JSON, referenced criteria and contracts in full, standards rules, completed task summaries | Implement only this task; use contract identifiers exactly; follow the cited standards rules and existing repo patterns; add or update tests in `test_targets` only when they are factory tests or new files; never modify existing repo tests; do not reformat unrelated code; run the task's tests before finishing |
| `fix_task.md` | the same plus `error_excerpt` and diff-guard violations | Fix the root cause shown; do not weaken, skip or delete tests; do not widen scope |
| `qa_author.md` | spec, contract tokens, test conventions, changed files | Write tests from the spec only, one or more per acceptance criterion, plus edge cases (empty input, invalid input, auth required, boundaries) and CR requirements; use the repo's test framework and fixtures; write only to the provided new file names |
| `compliance_review.md` | diff, standards rules | Return JSON `[{rule_id, file, line, severity, message}]`; `BLOCKER` only for a clear violation of a listed rule; anything else is `WARNING` |

## Build milestones

Build in this order. M1–M4 produce a factory that ships a tested feature on its own; M5–M7 add the remaining stages and operator surface. If time runs short, finish M1–M5 fully before starting M6.

### M1 — Foundation and proxy

- [ ] Project skeleton, `pyproject.toml`, `config.py`, `models.py`, `state_store.py`
- [ ] `app.py` serving `/v1` proxy routes and `/api/events`
- [ ] Proxy: key registry, streaming pass-through, usage ledger, caps
- [ ] `scripts/probe_models.py`
- [ ] Fixture repos in `tests/fixtures/` (Python + pytest, Node + vitest)

Acceptance: proxy unit tests pass; `probe` reports a working tool call against a real key; a streamed completion through the proxy appears in `ledger.jsonl`.

### M2 — Worker and git

- [ ] `opencode_runner.py` with per-call config, process-group timeout, NDJSON parsing, session capture
- [ ] `git_manager.py` with setup, commit, push, reset, original-test snapshot, factory-test registry

Acceptance: `run_agent` makes OpenCode edit a file in a fixture repo through the proxy, with tokens attributed to the task key; git tests pass against a bare remote.

### M3 — Scout and verifier

- [ ] `scout.py` with detection, install, service start, per-test baseline, strategy, `REPO_MAP.md`
- [ ] `test_results.py` parsers and `verifier.py`

Acceptance: both fixture repos produce correct per-test baselines; verifier detects a regression by test ID, ignores known failures, and fails on an edited original test.

### M4 — Plan, build, verify loop

- [ ] `contract_tokens.py`
- [ ] `planner.py` (`plan` only) with validation and repair
- [ ] `builder.py` with diff guard
- [ ] `orchestrator.py` stages `SCOUT` → `PLAN` → `BUILD`/`VERIFY` loop with retries, rollback, skip, commit and push
- [ ] `run_factory.py run` and `resume`

Acceptance: a hands-off run on each fixture repo with a three-sentence feature request ends with every task `DONE`, green tests, and commits pushed to the bare remote; killing the process mid-task and running `resume` completes the run.

### M5 — Deadline and change requests

- [ ] `deadline.py` and its integration in the orchestrator, including lockdown
- [ ] `change_request.py` (inbox, HTTP, interruption rules) and `delta_plan`
- [ ] `run_factory.py cr`

Acceptance: with a 15-minute freeze set, the run stops starting tasks at `WRAP_UP` and ends with a green pushed HEAD; a CR injected mid-task (early and late) and one injected during `LISTEN` are each absorbed and end green and pushed.

### M6 — QA, gate, standards, telemetry, escalation

- [ ] `qa_agent.py`
- [ ] `gate.py`
- [ ] `skills.py` with the sample pack and example checks
- [ ] `telemetry.py` with outbox, tested against a local mock receiver
- [ ] `escalation.py`
- [ ] Proxy: pre-stream failover, throttle, credit reserve

Acceptance: a full run produces `QA_REPORT.json` and `COMPLIANCE_REPORT.json`, commits only passing QA tests, and sends telemetry on every listed trigger; a forced 503 from the mock upstream fails over without breaking the run.

### M7 — Operator surface

- [ ] `frontend/index.html`
- [ ] Remaining API routes
- [ ] `run_factory.py preflight`, `serve`, `probe`

Acceptance: the control room shows a run live from start to `LISTEN`, accepts a CR and answers an escalation; `preflight` fails cleanly when the telemetry URL is unreachable.

### Final acceptance

On a real open-source full-stack repo (Python backend + React frontend) with an existing test suite: a feature request with explicit identifiers and a behaviour-changing CR injected around the midpoint, under a 75-minute freeze, completes hands-off with a green pushed HEAD, every contract token covered, telemetry accurate and spend recorded.

## Failure modes to handle

Each row needs code that handles it and at least one test that triggers it.

| Situation | Required handling | Module |
| --- | --- | --- |
| Dependency install fails | Try fallbacks in order; if all fail, run tests anyway and escalate only if the baseline cannot run at all | scout |
| Tests need Postgres, Redis or similar | Start docker-compose services if available, else mark those tests `env_blocked` | scout |
| Baseline has failing or flaky tests | Record as `known_failing`; exclude from the regression guard | scout, verifier |
| Test suite is slow | Switch to targeted tests per task; full suite at QA and gate only | scout, verifier |
| No structured test output available | Fall back to exit code and summary regex; mark run coarse | verifier |
| Model returns malformed tool calls or invalid JSON | One repair retry; then fail the task or escalate the plan | planner, builder |
| Agent loops or runs long | Proxy turn and token caps; wall-clock timeout with process-group kill | proxy, runner |
| Upstream 429 or 5xx before streaming | Backoff, then fail over to the next model | proxy |
| Upstream error mid-stream | Pass through; the task fails and retries normally | proxy, orchestrator |
| Free-tier request caps | Throttle to `UPSTREAM_RPM` | proxy |
| Agent edits an original test or unrelated files | Diff guard rejects; treated as a failure with the violation as feedback | builder |
| Task never passes | Rollback, one replan, then skip with dependents | orchestrator |
| CR contradicts committed behaviour or factory tests | Delta plan updates code and listed factory tests; original tests untouched | planner, QA |
| QA test is wrong | Contract-wins rule; failing QA tests deleted, never committed | QA |
| Push fails | Retry 3 times, then Tier-3 escalation | git manager |
| Process crash | Resume from `state.json`; remote already holds the last green commit | orchestrator |
| Telemetry endpoint down | Outbox and retry; never blocks the run | telemetry |
| Freeze approaching mid-task | Lockdown: kill, reset to last green, confirm push | deadline, orchestrator |

## Out of scope

- Running the factory in the cloud or across machines.
- Stacks other than Python and JavaScript/TypeScript beyond best-effort command detection.
- Editing or merging pull requests; the factory pushes directly to the configured branch.
- A built frontend toolchain for the control room.
- Calling any proprietary model at runtime.
