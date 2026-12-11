# How ForgeLine works

A plain-language guide to our software factory, with diagrams you can show others. The charts are Mermaid; GitHub, VS Code (with a Mermaid extension) and most Markdown viewers draw them. The end-to-end chart is also in [forgeline-flow.mmd](forgeline-flow.mmd) on its own.

## In one sentence

You give ForgeLine a **feature request** and a **git repo it has never seen**; it plans the work, has an AI coding agent write the code, checks every change against the repo's own tests, and pushes **only working code**, all before a fixed deadline and without a human writing code.

## The 60-second explanation

Think of a small, very disciplined software team where every role is a program:

| Role in a team | ForgeLine part | What it does |
| --- | --- | --- |
| New joiner reading the codebase | **Scout** | Works out the language, how to install it, how to run its tests, and which tests already pass |
| Tech lead | **Planner** | Turns the request into 2–6 small tasks, each with its own tests |
| Developer | **Builder** (OpenCode agent) | Writes the code for one task at a time |
| Code reviewer + CI | **Diff guard + Verifier** | Rejects changes that touch the wrong files or break any test |
| QA engineer | **QA agent** | Writes extra tests from the request alone, without seeing how the code was written |
| Release manager | **Final gate** | Last checks (all tests, every name from the request present, standards, no secrets), then ships |
| Project manager with a stopwatch | **Deadline governor** | Cuts scope as the freeze nears; never lets a broken build ship |
| Accountant | **LLM proxy + ledger** | Every AI call goes through it; it counts tokens and money and enforces budgets |

The one rule everything follows: **the code on the remote branch is always green.** A change is pushed only after the tests pass. A change that cannot pass is undone.

## 1. The big picture

```mermaid
flowchart LR
    OP(["Operator"]) -->|feature request| FL
    OP -.->|change request, mid-run| FL

    subgraph FL["ForgeLine (one process on your machine)"]
        direction TB
        ORC["Orchestrator<br/>runs the stages"]
        AG["OpenCode coding agent<br/>edits the code"]
        PX["LLM proxy<br/>keys, budgets, failover"]
        GM["Git manager<br/>commit, push, roll back"]
        UI["Control room<br/>web UI + live events"]
        ORC --> AG
        ORC --> GM
        AG -->|every AI call| PX
        ORC -.-> UI
    end

    PX -->|OpenAI-compatible API| LLM[("Open-weight models<br/>NVIDIA build")]
    AG <-->|reads and edits files| REPO[("Target repo<br/>on disk")]
    GM -->|green commits only| REMOTE[("Git remote<br/>target branch")]
    ORC -.->|progress snapshots| TEL[("Telemetry endpoint")]
```

Key points to say out loud:

- **The AI only edits files.** It never commits or pushes; the git manager does that, and only after tests pass.
- **The AI never talks to the model provider directly.** Every call goes through our proxy, which gives each task its own key, caps its turns and tokens, and switches to a backup model if the main one fails.
- **Everything runs locally**; only model calls and telemetry leave the machine.

## 2. A run from start to finish

```mermaid
flowchart TD
    START(["Feature request + repo"]) --> SCOUT

    SCOUT["1 · SCOUT<br/>detect stack, install,<br/>run tests = baseline"] --> PLAN
    PLAN["2 · PLAN<br/>2–6 tasks + contract tokens<br/>(exact names from the request)"] --> LOOP

    subgraph LOOP["3 · BUILD and VERIFY, one task at a time"]
        direction TB
        B["Agent writes the code"] --> V{"Tests green<br/>and diff OK?"}
        V -->|yes| SHIP["Commit + push"]
        V -->|no| FIX["Fix attempt<br/>(same agent session)"]
        FIX --> V
    end

    LOOP --> QA["4 · QA<br/>independent tests written<br/>from the request only"]
    QA --> GATE["5 · FINAL GATE<br/>full suite, every token present,<br/>standards, secret scan"]
    GATE --> LISTEN["6 · LISTEN<br/>wait for change requests<br/>until the freeze"]
    LISTEN -->|change request arrives| PLAN
    LISTEN -->|freeze reached| DONE(["Last green commit<br/>is the result"])
```

| Stage | Output you can open (in `<repo>/.factory/`) |
| --- | --- |
| Scout | `REPO_MAP.md`, `baseline.json` |
| Plan | `INCEPTION_SPEC.md`, `TASKS.json`, `CONTRACT_TOKENS.json`, `ASSUMPTIONS.md` |
| Build / verify | commits on the remote, `ledger.jsonl` (spend) |
| QA | `QA_REPORT.json` |
| Gate | `COMPLIANCE_REPORT.json` |
| Whole run | `state.json` (for resume), `events.jsonl` (everything that happened) |

## 3. What happens to one task

```mermaid
flowchart TD
    T(["Next task"]) --> BASE["Remember current commit<br/>(the safe point)"]
    BASE --> BUILD["Agent writes code"]
    BUILD --> GUARD{"Diff guard:<br/>right files only?<br/>original tests untouched?"}
    GUARD -->|no| FAIL
    GUARD -->|yes| TEST{"Run tests:<br/>anything that passed before<br/>still passes? new tests pass?"}
    TEST -->|yes| SHIP["Commit + push<br/>task DONE"]
    TEST -->|no| FAIL{"Fix attempts left?<br/>(2 normally, fewer near deadline)"}
    FAIL -->|yes| FIX["Agent gets the error output<br/>and tries again"]
    FIX --> GUARD
    FAIL -->|no| ROLL["Roll back to the safe point"]
    ROLL --> REPLAN{"Time to replan?"}
    REPLAN -->|yes| NEW["Replace the task with<br/>1–3 smaller tasks"]
    REPLAN -->|no| SKIP["Skip the task<br/>(and tasks that depend on it)"]
```

Why this matters: a failed task never leaves broken code behind. The worst outcome is that a task is skipped and the rest still ship.

## 4. Who talks to whom during one task

```mermaid
sequenceDiagram
    autonumber
    participant O as Orchestrator
    participant A as OpenCode agent
    participant P as LLM proxy
    participant M as Model (NVIDIA)
    participant V as Verifier
    participant G as Git manager

    O->>P: Issue a key for this task (model pinned, caps set)
    O->>A: Start agent with task prompt + key
    loop Up to the turn and token caps
        A->>P: Chat request (tool calls)
        P->>M: Forward (retry, then backup model on 429/5xx)
        M-->>P: Streamed reply
        P-->>A: Same bytes, usage logged to ledger
        A->>A: Read and edit files
    end
    A-->>O: Finished (or timed out)
    O->>P: Revoke the key
    O->>V: Run the tests
    V-->>O: Pass / fail per test (exit codes, not AI opinion)
    alt All green
        O->>G: Commit and push
    else Something broke
        O->>A: Fix attempt with the error output
    end
```

## 5. The deadline

The run has a hard **code freeze**. ForgeLine works backwards from it (minus a safety margin) and gets stricter as it approaches:

```mermaid
flowchart LR
    N["NORMAL<br/>full process"] -->|25 min left| L["LEAN<br/>one QA pass, one fix retry,<br/>no AI compliance review"]
    L -->|15 min left| W["WRAP_UP<br/>no new tasks start"]
    W -->|8 min left| K["LOCKDOWN<br/>stop the agent, reset to the<br/>last green commit, confirm push"]
```

It also keeps a time reserve for the change request that is expected mid-run: optional work is refused if it would eat into that reserve.

**Ship less, never ship red.**

## 6. When a change request arrives

```mermaid
flowchart TD
    CR(["Change request"]) --> IN{"How did it arrive?"}
    IN -->|"control room / API"| Q["One queue<br/>(duplicates ignored,<br/>survives a crash)"]
    IN -->|"file in .factory/inbox"| Q
    IN -->|"polled URL"| Q
    Q --> BUSY{"Is a task running?"}
    BUSY -->|"started under 60 s ago"| INT["Stop it, roll back,<br/>plan around the change"]
    BUSY -->|"further along"| WAIT["Let it finish first"]
    BUSY -->|"idle / listening"| DP
    INT --> DP["Delta plan:<br/>new tasks, cancel ones<br/>the change makes obsolete"]
    WAIT --> DP
    DP --> RUN["Same build → verify → ship loop,<br/>then QA and gate again"]
```

Every change request is recorded as a human input and reported in telemetry.

## 7. When something goes wrong

| Problem | What ForgeLine does |
| --- | --- |
| Model returns errors or rate-limits | Retries, then switches to the next model in the fallback list (only before any reply has started) |
| Agent hangs or loops | Turn cap, token cap and a timeout per task; the whole process tree is killed |
| Change breaks a test | Fix attempts, then roll back to the last green commit |
| Process crashes or is stopped | `resume` reloads `state.json`, resets any half-done task and carries on |
| Push fails | Retries; then escalates (or auto-applies a default in dark-factory mode) |
| Budget runs low | Holds back a reserve for change-request work |
| A human must decide something | Only four cases may ask; in dark-factory mode the proposed default is applied after a timeout and written to `ASSUMPTIONS.md` |

## 8. The ground rules (invariants) in plain words

1. **Always shippable**: the pushed branch is always green.
2. **Tests decide, not the AI**: pass/fail comes from test exit codes only.
3. **Use the exact names asked for**: endpoints, functions, status codes are used character for character, and the gate checks them.
4. **Never touch the existing tests**: the factory may add tests, never edit or delete the original ones.
5. **The deadline wins**.
6. **Stay in scope**: no unrelated refactors or upgrades.
7. **No silent human input**: every human action is logged and reported.
8. **Don't litter the repo**: working files stay in `.factory/`, hidden from git.
9. **Nothing can hang**: every wait and retry has a limit.

## 9. How you operate it

```mermaid
flowchart LR
    A["Fill in .env<br/>provider, models,<br/>freeze time, budget"] --> B["probe<br/>do the models<br/>make tool calls?"]
    B --> C["preflight<br/>push access, freeze,<br/>telemetry, budgets"]
    C --> D["run<br/>or Start in the<br/>control room"]
    D --> E["Watch at<br/>127.0.0.1:8000"]
    E --> F["Send change requests<br/>answer escalations"]
```

Commands are in [HOW_TO_RUN.md](../HOW_TO_RUN.md); the module-by-module description is in [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md).

## Glossary

| Term | Meaning |
| --- | --- |
| **Baseline** | Which tests passed before ForgeLine changed anything; a "regression" is a test that passed in the baseline and now fails |
| **Contract token** | An exact identifier from the request (`/api/items`, `divide`, `404`) that must appear in the delivered code |
| **Diff guard** | A check on what files a task changed, before tests even run |
| **Delta plan** | A small plan that adds, replaces or cancels tasks after a failure or a change request |
| **Dark-factory mode** | Fully hands-off: questions to humans are answered with their default after a timeout |
| **Code freeze** | The hard deadline; the last green commit pushed before it is the result |
| **OpenCode** | The open-source coding agent ForgeLine runs headless, one session per task |
