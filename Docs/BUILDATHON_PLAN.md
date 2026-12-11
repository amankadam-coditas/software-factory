# Buildathon plan: closing the gaps

Today is the event. The slides (`software-factory-session.pdf`) and the brief (`event-context-intent.md`) were checked against the code. This plan covers ten items in judging-weight order, then a build order with a cut line, because the whole list does not fit before the 1:30 PM checkpoint.

Every item keeps the invariants in `CLAUDE.md`. Each new limit becomes a `Settings` field, each new behaviour emits an event, and each change gets a test using the fake OpenCode agent.

## Status

| Item | State |
| --- | --- |
| 10 deadline settings | built and tested |
| 1 build gate | built and tested. Also: a frontend with no tests is now detected as a stack and verified by its build and typecheck |
| 8 telemetry | built and tested. The status block is also shown on the control room overview |
| 2 QA fix loop | built and tested. The fix is committed first, then the tests, each green on its own |
| 5 pack-driven checks | built and tested. Nested skill folders are read, and preflight shows the check count and any warnings |
| 6 tests-required rule | built and tested |
| 3 rehearsal runs | not started: needs provider credits and a target repo |
| 9 trail in the fork | built and tested: `Factory-*` commit trailers, a `forgeline-run-report` branch pushed after each gate and at run end, and `run_factory.py export` |
| 7, 4 (below the cut line) | not started |

## Timeline constraints

| Time | What it means for this plan |
| --- | --- |
| 9:00 kickoff | The skills pack (Potato login, Sunset UI, brand) and the telemetry protocol are revealed. Items 5 and 8 are built to be **configured**, not coded, after this. |
| 10:30–13:30 | Main build window. |
| 13:30 | Midday checkpoint: push a working factory. Everything above the cut line must be merged and green by then. |
| ~14:00 | Challenge revealed. From then on, nobody edits the target repo's code. Factory fixes are still allowed, but they are risky. |
| 15:30 | Code freeze. |

---

## P0: the feature works (criterion #1)

### 1. Use the frontend build as a verification gate

**Gap.** `scout.py` sets `StackInfo.build_cmd` (`npm run build`), but only `write_repo_map` reads it. `verify()` never runs it, so a change that breaks the Vite build can still be committed and pushed as green.

**Change**
- `scout.py` `_check_static_tools`: run `build_cmd` once at baseline. If it fails or times out, add a note and set it to `None`, the same rule the typecheck already follows.
- `verifier.py`: add `_build(changed, scout, repo, s)` next to `_typecheck`. It runs for every stack that has a `build_cmd` and changed files under its root, with timeout `BUILD_TIMEOUT_SEC`. Add `build_ok` to `Verdict`, include it in `passed`, add "build failed" to `reasons`, and append the tail of the build output to `_excerpt` so the fix retry can see it.
- `config.py`: add `BUILD_TIMEOUT_SEC: int = 300` and `VERIFY_BUILD: bool = True`.
- Builds write to `dist/`. Confirm `dist/` is gitignored in the target repo, or add the build output dir to `.git/info/exclude`, never `.gitignore` (invariant 8). `git_manager.restore_tracked_junk` already covers tracked output.

**Tests:** extend `test_scout_verifier.py` with the `node_app` fixture and a `build` script that fails when a marker file exists. A verify with the marker fails with "build failed". A build that is red at baseline is never used as a gate.

**Effort:** about 40 min.

### 2. QA: fix the code, don't throw away the failing tests

**Gap.** `qa_agent.run_qa` allows one triage and one builder fix. Whatever still fails is deleted (`qa_agent.py:329`). If the final verify fails, every QA test is reset, including the ones that passed (`qa_agent.py:351`). Tests written from the spec that fail are the best signal we have for the judges' hidden tests.

**Change** (all in `qa_agent.py`)
- **Fix loop.** Replace the single `QA-FIX` with a loop bounded by `governor.max_fix_retries(settings.QA_FIX_ROUNDS)` and `may("qa_extra")`. Each round:
  1. snapshot the HEAD and working tree (commit-free: `git stash create` or a temp list of changed files);
  2. run `builder.build_task` with the current failure excerpt, reusing the session of the previous fix round;
  3. rerun the QA tests **and** the impacted original tests through `verify(...)`.

  Keep the round only if it has no regressions and fewer code-side failures. Otherwise discard the fix files back to the snapshot and stop. Stop early when nothing fails.
- **Drop only what triage blames on the test.** Tests in `test_wrong` that QA could not repair are dropped, as now. Code-side failures that are still red after the loop are dropped too, because HEAD must stay green, but they are recorded as **known gaps**: a new `QAReport.known_gaps: list[{id, reason, spec_clause}]` and a `qa_known_gap` event.
- **Partial keep.** If the final verify fails only because of the builder fix, roll back the fix files alone and re-verify the QA tests on their own. Commit the tests that pass instead of resetting everything.
- **Separate the commits.** Commit the passing QA tests first (`test(factory): ...`), then each kept fix as `fix(QA-FIX-n): ...`. A later failure then can't take the tests with it.
- `config.py`: add `QA_FIX_ROUNDS: int = 3`.
- Known gaps feed telemetry's "stuck on" (item 8) and the run report (item 9).

**Tests (`test_m6.py`):**
- The fake agent fixes a defect on round two, and the test is kept.
- A fix that causes a regression is discarded and the passing QA tests are still committed.
- A test that is still failing ends up in `known_gaps`.
- In the LEAN phase, the loop stops after one round.

**Effort:** about 90 min.

### 3. Dress rehearsal on a real full-stack repo

**Gap.** The spec's acceptance run has never been done (PROJECT_CONTEXT §9).

**Plan**
- Pick a small open-source FastAPI + React repo whose backend tests run without Docker or Postgres. The event repo must run locally, so it will probably look like that. Fork it to a scratch GitHub repo or use a local bare remote outside this repo.
- Run 1, right after items 1 and 8: `run --dark` with a 45-minute freeze and a change request dropped into `.factory/inbox/` at the midpoint.
- Run 2 before the 13:30 checkpoint: confirm that items 2 and 5 behave the same.
- Write down any failure mode in a scratch file. Fix only crashes and red pushes. Leave quality improvements until after the checkpoint.
- **This spends provider credits.** On the event key, use the cheapest working model for the rehearsal.

**Effort:** about 60 min each, mostly waiting. Use the wait to build the next items.

---

## P1: standards and self-checks (criteria #2 and #5)

### 4. Browser checks: phone, desktop, clicks, accessibility

**Gap.** Slide 9 ("test any kind of feature") and slide 12 ("Sunset UI … screenshot check") ask for browser checks. Today the only checks are unit test runners.

**Change:** a new module, `backend/core/ui_check.py`, run in the gate after the full suite.
- **Trigger:** the diff touches `.tsx`, `.jsx`, `.css` or `.vue` files under a node stack that has a `dev`, `preview` or `start` script. Otherwise the check is skipped and the skip is recorded.
- **Serve:** prefer `npm run build` followed by `npx vite preview --port <UI_CHECK_PORT> --strictPort`, falling back to the `dev` script. Run it through `proc.py` so the whole process tree is killed. Wait for the port with a deadline of `UI_CHECK_BOOT_SEC`.
- **Routes:** the planner adds `ui_routes: list[str]` to `Spec` and to the `plan.md` JSON, which is the pages the feature touches. The default is `["/"]`. At most `UI_CHECK_MAX_ROUTES`.
- **Checks** use Playwright for Python, installed in the factory's own venv, not the target repo. For each route, at 375×812 and 1280×800:
  - BLOCKER: HTTP status is 400 or higher, an uncaught `pageerror`, or a blank page (no text in `body` after network idle).
  - WARNING: horizontal overflow at phone width (`scrollWidth > clientWidth + 1`).
  - WARNING: `console.error` messages, excluding failed network calls to an API that isn't running.
  - "Real clicks": click every visible `button` and `a[href^="/"]` in turn, up to `UI_CHECK_MAX_CLICKS`, and treat a new `pageerror` as a BLOCKER.
  - Accessibility (WARNING): images without `alt`, buttons and inputs without an accessible name (from `page.accessibility.snapshot()`), and body text contrast below 4.5:1 from computed styles. There's no axe download, so it works offline.
- **Evidence:** screenshots go to `.factory/screens/<route>-<viewport>.png`, findings go to `COMPLIANCE_REPORT.json` with `source: "ui_check"`, and a `ui_check` event is emitted. The control room shows the screenshots in the gate panel.
- **Fixes:** BLOCKERs join the existing gate blocker list, so they get the existing single compliance fix task through `run_fix`, followed by a recheck.
- **Bounds:** `UI_CHECK_TIMEOUT_SEC` (total), `UI_CHECK_BOOT_SEC`, `UI_CHECK_PORT`, `UI_CHECK_MAX_ROUTES`, `UI_CHECK_MAX_CLICKS` and `UI_CHECK_ENABLED`. The deadline governor gets a new work kind, `ui_check`, refused in WRAP_UP.
- **Windows:** run `uv run playwright install chromium` **before the event** and add the result to preflight (`backend/preflight.py`: "chromium available").

**Tests:** a tiny static fixture site served by `python -m http.server` stands in for Vite. Cover a blank page (BLOCKER), a script that throws on click (BLOCKER), an overflowing div (WARNING), and the skip when the diff has no UI files. Mark these tests `@pytest.mark.browser` so they can be skipped where Chromium isn't installed.

**Effort:** 2.5–3 h. This is the largest item and sits **below the cut line** if time runs short.

### 5. Standards checks driven by the skills pack

**Gap.** The deterministic checks are three hard-coded patterns (`skills.py:283-368`) configured through three `.env` values. Potato login and Sunset UI will arrive at 9:00 with their own import names, components and rules. Frontend auth isn't checked at all.

**Change**
- Teach the loader a machine-checkable block. Inside any pack `.md`, a fenced ```` ```forgeline-checks ```` YAML block, or a `checks:` key in YAML packs, lists rules:
  ```yaml
  - id: potato-login
    kind: require_pattern        # require_pattern | forbid_pattern | require_import | forbid_import
    files: "frontend/src/**/*.{tsx,jsx}"
    when: "<Route|createBrowserRouter|path:"   # only check files whose added lines match this
    pattern: "PotatoGuard|usePotatoAuth"
    severity: BLOCKER
    message: "New routes must be wrapped in PotatoGuard"
  - id: sunset-ui
    kind: forbid_pattern
    files: "**/*.{tsx,jsx}"
    pattern: "<(button|input|select|dialog)\\b"
    message: "Use Sunset UI components"
  ```
- A generic `check_pack_rules(diff, repo, standards)` runs these against added lines. The patterns are regexes evaluated per added line. `require_*` rules look at the whole changed file. The three existing checks stay as they are, as defaults for when the pack has no checks block.
- `CompiledStandards` gets `checks: list[PackCheck]`, a new model in `models.py`. `run_checks` takes `standards`.
- Prompts: every pack rule (prose and checks) is already passed to the builder via `standards`. Also make sure `plan.md` gets the auth and UI rules, so the planner adds a task step that uses Potato and Sunset UI.
- **"Login test" (slide 12):** when a rule has `area: auth`, the `qa_author.md` prompt adds one instruction: write a test proving that the new endpoint or route rejects an unauthenticated request. That makes it an executed check, not just a pattern match.
- **Day-of step:** at 9:00, write the checks block for the real pack, which takes about 15 minutes. Preflight lists how many checks were compiled.

**Tests:** pack fixtures under `tests/fixtures/packs/`. Each rule kind produces a finding on a crafted diff, the `when` filter skips unrelated files, and a malformed block becomes a load warning, not a crash.

**Effort:** about 75 min.

### 6. "Every change has tests" as a gate rule

**Gap.** The gate passes even when QA kept no tests.

**Change** in `gate.py`: after step 1, if any `feature` task is DONE and the run has no factory tests covering the change (`git.factory_tests` is empty, or `qa_tests_added == 0` and no DONE task changed a test file), then:
- If `may("qa")` and QA rounds remain, record the finding `testing-required` and return a flag so `_qa_and_gate` runs QA round 2. The round logic already exists through `state.qa_rounds`.
- Otherwise record it as a BLOCKER-level finding in `COMPLIANCE_REPORT.json`, labelled "no tests for the change".

The feature is never reverted for this, because a working feature outweighs the test rule.

**Tests:** a gate with zero factory tests triggers a second QA round. In WRAP_UP it reports the finding instead.

**Effort:** about 30 min.

### 7. A second reviewer: "did we build what was asked?"

**Gap.** The LLM review only checks standards, uses the fast tier, and is refused in LEAN. Nothing checks the diff against the ticket from outside the builder (slide 11).

**Change**
- New prompt `backend/prompts/spec_review.md`. Input: the `INCEPTION_SPEC.md` acceptance criteria, the contract tokens, the change request texts and the diff (truncated to `REVIEW_DIFF_MAX`). Output: JSON `{"complete": bool, "missing": [{"requirement": str, "evidence": str, "files": [str]}]}`.
- Model diversity: add `MODEL_REVIEW: str = ""` to `config.py` and a `review` tier in `chain_for` (`MODEL_REVIEW`, then the fast chain). The model is reached through the proxy as usual. Pick a model from a different family than the coding primary when re-ranking with `pick-factory-model`.
- In `gate.py`, after contract coverage (step 2), run the spec review. If it says something is missing and `may("task")`, run one fix task through `run_fix` with the missing requirements as the description, then re-verify. The result goes into `GateReport.spec_review`.
- Deadline: a new work kind, `spec_review`, allowed in LEAN (it's worth more than the compliance review) and refused in WRAP_UP.
- Model text is **never** used as verification (invariant 2). The review can only *trigger* work, and that work still has to pass verification.

**Tests:** the fake agent returns `complete:false`, which leads to one fix task. Invalid JSON is recorded as "failed" with no fix. In WRAP_UP the review is skipped.

**Effort:** about 45 min.

---

## P2: autonomy, trail and observability (criteria #3, #4 and #8)

### 8. Telemetry in the status-report shape

**Gap.** `format_payload` sends the snapshot unchanged. Slide 20 wants team, task "3 of 7 · title", station, tests "14 of 16 passing", commits, cost and stuck on. The snapshot has no team, no current task, no station, no total test count and no stuck-on field.

**Change**
- `models.TelemetrySnapshot` gets these new fields:
  - `team`
  - `current_task_index` and `current_task_title`
  - `station`: the SDLC name for the stage. SCOUT→understand, PLAN→plan, BUILD→build, VERIFY/QA→test, GATE→review, LISTEN/DONE→done.
  - `tests_total`
  - `stuck_on`: the first of an open escalation, the active task's last failure reason, a deadline stop, or known gaps from item 2. Otherwise "nothing".
  - `human_inputs`: a list of `{at, kind, summary}`
  - `known_gaps`
- `TelemetryReporter.format_payload` follows `TELEMETRY_FORMAT` (`json` | `status_text` | `both`). `status_text` renders exactly the slide-20 block. `TELEMETRY_FIELD_MAP` (a JSON dict) renames and filters keys, so the organizers' schema is a `.env` change.
- Every send also writes `.factory/STATUS.md` with the text block. The control room overview shows the same block.
- `config.py`: add `TEAM_NAME`, `TELEMETRY_FORMAT`, `TELEMETRY_FIELD_MAP` and `TELEMETRY_EXTRA_HEADERS`. Lower the default `TELEMETRY_INTERVAL_SEC` to 120 or keep it as is, since "every few minutes" is met.
- Preflight: a dry-run POST that shows the formatted payload.

**Tests:** the text block matches a golden string. The field map renames and drops keys. `stuck_on` picks an open escalation over a failure reason.

**Effort:** about 60 min. Do this **early**, because the protocol arrives at 9:00.

### 9. Leave a trail in the fork

**Gap.** Judges look at the fork. The trail (ledger, events, reports) lives in `.factory/`, which is never pushed (invariant 8).

**Change**
- **Commit trailers:** `GitManager.commit(message, trailers=...)` adds `Factory-Task`, `Factory-Stage`, `Factory-Tests: <passed>/<total>`, `Factory-Tokens`, `Factory-Cost-USD`, `Factory-Model` and `Factory-Human-Inputs`. `_ship`, QA and gate fix commits fill them in from the ledger totals for the task key.
- **Report branch:** at run end and after each gate, `git_manager.publish_report(branch=REPORT_BRANCH)` writes a single commit containing `RUN_REPORT.md` and copies of `INCEPTION_SPEC.md`, `TASKS.json`, `QA_REPORT.json`, `COMPLIANCE_REPORT.json`, `ledger.jsonl` and `events.jsonl` (truncated to `REPORT_MAX_BYTES`). It uses plumbing only (`hash-object`, `mktree`, `commit-tree`, push to `refs/heads/<REPORT_BRANCH>`), so the working tree and the target branch are never touched. It is best effort: a failure is logged and never blocks the run.
- `RUN_REPORT.md` covers the timeline of stages, tasks with commit SHAs, test totals, change requests and how they were absorbed, every human input, known gaps, and spend per model.
- `config.py`: add `REPORT_BRANCH: str = "forgeline-run-report"` (empty disables it) and `REPORT_MAX_BYTES`.
- CLI: `run_factory.py export --repo <path> --out <zip>` bundles `.factory/` without `venv/` or `results/`.

**Tests:**
- The trailers appear in `git log --format=%B`.
- `publish_report` creates the branch on a bare remote while the target branch and the working tree stay byte-identical.
- A push failure doesn't raise.

**Effort:** about 60 min.

### 10. Deadline thresholds as settings

**Gap.** `LEAN_MIN`, `WRAP_UP_MIN` and `LOCKDOWN_MIN` are hard-coded (`deadline.py:24`), which breaks invariant 9.

**Change:** add `LEAN_MIN: int = 25`, `WRAP_UP_MIN: int = 15` and `LOCKDOWN_MIN: int = 8` to `Settings`. `DeadlineGovernor.__init__` takes them and `from_settings` passes them, keeping the current defaults. Validate that `LOCKDOWN < WRAP_UP < LEAN`.

**Tests:** custom thresholds change the phase boundaries. Invalid ordering is rejected.

**Effort:** about 15 min.

---

## Build order and cut line

| # | Item | Effort | Files |
| --- | --- | --- | --- |
| 1 | 10 deadline settings | 15 m | `deadline.py`, `config.py` |
| 2 | 1 build gate | 40 m | `verifier.py`, `scout.py`, `models.py` |
| 3 | 8 telemetry (configure after 9:00) | 60 m | `telemetry.py`, `models.py`, `preflight.py`, frontend overview |
| 4 | 3 rehearsal run 1 (in the background) | 60 m wall | none |
| 5 | 2 QA fix loop | 90 m | `qa_agent.py`, `models.py` |
| 6 | 5 pack-driven checks (configure after 9:00) | 75 m | `skills.py`, `models.py`, `qa_author.md`, `plan.md` |
| 7 | 6 tests-required rule | 30 m | `gate.py`, `orchestrator.py` |
| 8 | 3 rehearsal run 2, then **push for the 13:30 checkpoint** | 60 m wall | none |
| **cut line** | | | |
| 9 | 9 trailers and report branch | 60 m | `git_manager.py`, `orchestrator.py`, `run_factory.py` |
| 10 | 7 spec reviewer | 45 m | `gate.py`, `spec_review.md`, `config.py`, `deadline.py` |
| 11 | 4 browser checks | 2.5–3 h | `ui_check.py` (new), `gate.py`, `planner.py`, `preflight.py` |

Above the cut line is about 6 h of work, with the rehearsals running while other items are built. Items below the line go in only if the checkpoint push is already green. Any item that isn't finished by about 13:45 is left out of the challenge run rather than shipped half-done.

**Parallel work.** Items 1, 2, 5, 8 and 10 touch mostly separate files, so they can run as separate sessions. The shared spots are `config.py` and `models.py`, which get small additive edits, so merge conflicts there are trivial. Items 6, 7 and 4 all edit `gate.py`, so one session has to do them in order.

**Verification for every item:** run the item's own test file first, then the full suite in the background (`uv run pytest -q`, about 8 min) before each push, and `npm run typecheck` / `npm run build` for frontend changes.

## Day-of checklist

- [ ] 9:00: put the provider and key in `.env`, re-rank the models with `pick-factory-model` (spends credits), set `MODEL_REVIEW` to a different family, and run `probe`.
- [ ] 9:00: drop the skills pack into `skills/` and write the `forgeline-checks` block (item 5).
- [ ] 9:00: set `TELEMETRY_URL`, the key, `TEAM_NAME`, `TELEMETRY_FORMAT` and `TELEMETRY_FIELD_MAP` from the protocol, then do a preflight dry-run POST (item 8).
- [ ] Before 10:30: `uv run playwright install chromium` (item 4), and `npm run build` for the control room.
- [ ] 13:30: push the factory repo and tag the checkpoint commit.
- [ ] Reveal: fork, clone, `preflight --repo`, set `CODE_FREEZE_AT` with a timezone offset, then `run --dark`.
- [ ] During the run: only watch, restart (`resume`) and answer escalations, and log each one. Relay the change request through the inbox or `POST /api/change-request`.
- [ ] 15:30: confirm the pushed HEAD is green and the report branch exists.
