# ForgeLine: how to run it

ForgeLine is an autonomous software factory. You give it a git repository and a problem
statement; it plans the work, writes the code and tests with coding agents, checks everything
itself, and pushes green commits to `main` until the code freeze. After you start a job you only
watch, restart or answer its questions.

## 1. Install (once)

You need Windows, macOS or Linux with:

- Python 3.13 and [uv](https://docs.astral.sh/uv/)
- Node.js 22 or later, and the package manager the target repo uses (pnpm, npm or yarn)
- git, plus the GitHub CLI `gh` signed in (`gh auth login`) or a `GH_TOKEN`, for private repos
  and GitHub issues
- Docker, if the target repo runs services (for example PostgreSQL) with Docker Compose
- [OpenCode](https://opencode.ai) (the coding agent ForgeLine drives)
- Google Chrome, or run `uv run playwright install chromium`, for the real-browser check

```powershell
git clone <this repo> forgeline
cd forgeline
uv sync
cd frontend; npm install; npm run build; cd ..
Copy-Item .env.example .env
```

## 2. Configure `.env`

Everything the factory needs comes from `.env` (see the comments in `.env.example`). The
minimum:

| Setting | What to put |
| --- | --- |
| `UPSTREAM_BASE_URL`, `UPSTREAM_API_KEY` | Any OpenAI-compatible endpoint and its key. Switching provider is these two lines. |
| `MODEL_CODING_PRIMARY`, `MODEL_FAST` | Model names at that endpoint (open-weight models work; `MODEL_CODING_FALLBACKS` is an optional comma-separated list). |
| `CODE_FREEZE_AT` | The freeze time with its UTC offset, for example `2026-12-12T15:30:00+05:30`. |
| `TELEMETRY_URL`, `TELEMETRY_API_KEY`, `TELEMETRY_FORMAT` | The status screen endpoint and token; `factory_floor` sends stages, a heartbeat every 60 s and `done`. Leave the URL empty to run without one. |
| `DARK_FACTORY_MODE` | `true`: questions it cannot ask in time are decided on purpose and written down; `false`: it waits for your answer. |

Standards for the target codebase can go in `skills/` as Markdown (see `skills/_sample_pack/`).
UI libraries that ship agent rules in their npm package (`agents/llms.txt`) are found
automatically after install.

## 3. Check before you start

```powershell
uv run python run_factory.py probe
uv run python run_factory.py preflight --repo C:\work\target --clone https://github.com/<owner>/<repo>
```

`probe` makes one tool call to each configured model. `preflight` clones the repo if needed and
checks the models, a dry-run push to `main`, the freeze time, the status endpoint, the
standards pack, OpenCode and the budgets. Every line must say PASS.

## 4. Start a job

Save the problem statement as a file (for example `problem.md`), then:

```powershell
uv run python run_factory.py run --repo C:\work\target --clone https://github.com/<owner>/<repo> --feature problem.md --dark
```

- `--clone` makes the factory clone the (private) repository into `--repo` first; leave it out
  when `--repo` is already a checkout.
- `--dark` lets it decide unclear points itself and record them, instead of waiting.
- `--no-listen` stops after the first delivery instead of watching for new stories.

It runs until the freeze. Ctrl+C stops it safely; `main` always holds the last green commit.
Continue with:

```powershell
uv run python run_factory.py resume --repo C:\work\target
```

Or start it from the control room: `uv run python run_factory.py serve --repo C:\work\target`,
open http://127.0.0.1:8000, click **Start a run**, and paste the problem statement or load it
from a `.md`, `.txt` or `.pdf` file. Change requests go in the change request box the same way.

## 5. Follow the job

Open the control room at **http://127.0.0.1:8000**. It shows the stage, the deadline phase and
countdown, each task with its retries and commit, the tests against the baseline, tokens and
cost, the live agent log, and any question the factory is waiting on (answer it there; every
answer is logged as a human intervention).

The stages, in order, and what to look for:

| Stage | What happens | Where to see it |
| --- | --- | --- |
| scout | Installs packages, starts Docker services, runs the existing tests (the green baseline), maps the repo. | `.factory/baseline.json`, `.factory/REPO_MAP.md` |
| plan | Writes acceptance criteria, exact identifiers to keep, and small ordered tasks. The last task updates the README. | `.factory/INCEPTION_SPEC.md`, `TASKS.json`, `ASSUMPTIONS.md` |
| build | One coding agent per task writes code and tests. | live log; `.factory/prompts/`, `.factory/agent-logs/` |
| verify | The factory runs the tests, type check and build itself and judges by exit codes. A failure goes back to the agent; a task that cannot pass is rolled back. | task list (retries, notes) |
| qa | A separate agent writes acceptance tests from the spec. | `.factory/QA_REPORT.json` |
| gate | Second check before every push: a reviewer agent that did not write the code, plus fixed checks (original tests untouched, identifiers, standards). | `.factory/COMPLIANCE_REPORT.json` |
| listen | Feature shipped. Opens the app in a real browser (screenshots), commits the trail, then turns each new GitHub issue into a story that goes through plan to gate again. | `.factory/BROWSER_REPORT.json`, `.factory/screens/` |
| done | The freeze: no new work, last green commit confirmed on `main`, final report sent. | `FACTORY.md` on `main` |

From the command line, `.factory/STATUS.md` always holds a short status block, and
`.factory/events.jsonl` every event in order. Extra stories can also be given by hand:

```powershell
uv run python run_factory.py cr --repo C:\work\target --text "Also show the five most reviewed cards"
```

## 6. What ends up on `main`

- The feature, with the tests the factory added, and the README updated.
- `FACTORY.md`: how the factory works, how it tested its own work, the decisions it made and
  why, where it got stuck and what people did.
- `factory-logs/`: run report, events, model-call ledger, every prompt, every agent's output
  and the browser screenshots (secrets redacted).
- Every commit is authored by `ForgeLine` and carries `Factory-*` trailers (task, tests,
  tokens, cost, model, human inputs).

## 7. Development

```powershell
uv run pytest -q          # full suite, about 12 minutes; no test reaches a real model
uv run pytest tests/test_trail.py -q
cd frontend; npm run typecheck
```

`HOW_TO_RUN.md` has the operator details and the API; `CLAUDE.md` lists the invariants every
change must keep.
