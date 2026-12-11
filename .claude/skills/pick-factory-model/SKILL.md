---
name: pick-factory-model
description: Choose the coding, fallback and fast models for ForgeLine (this software factory and its OpenCode harness) when the LLM provider, API key or model catalogue changes. Use when the user switches provider (NVIDIA, OpenRouter, Together, Groq, a self-hosted vLLM...), asks which model to use for MODEL_CODING_PRIMARY / MODEL_CODING_FALLBACKS / MODEL_FAST, sees slow or failing agent calls, or wants to re-validate the current lineup before a run.
---

# Pick models for ForgeLine

ForgeLine drives OpenCode, which works **only through tool calls**, under hard limits:
`MAX_TURNS_PER_TASK` model calls (default 18) inside `TASK_TIMEOUT_SEC` (default 240 s),
every call carrying roughly **16k prompt tokens** of system prompt and tool schemas. A
model is suitable only if it (1) makes correct tool calls every time, (2) keeps the
agent loop going (reads, then edits with the right arguments), and (3) is fast **at a
16k-token prompt**, not just on a ping. Intelligence matters only among models that
pass those three.

## Hard rules

- Never print, echo, log or commit the API key. It lives only in `.env` (gitignored).
- The spec forbids proprietary models at runtime (OpenAI, Anthropic, Google Gemini
  hosted APIs). Pick open-weight models served by the provider.
- Probing costs real requests. Tell the user roughly how many calls a probe makes
  (`models x (4 x samples + 1)`) before running `--auto-candidates` on a large catalogue.
- Change `.env` only after showing the user the ranked table and the proposed lineup.

## Procedure

Run everything from the project root with the project venv
(`.venv/Scripts/python` on Windows, `.venv/bin/python` elsewhere).

1. **Point `.env` at the provider.** Set `UPSTREAM_BASE_URL` (OpenAI-compatible, ends in
   `/v1`), `UPSTREAM_API_KEY`, `UPSTREAM_EXTRA_HEADERS` (OpenRouter wants
   `HTTP-Referer` and `X-Title`; most others `{}`) and `UPSTREAM_RPM` (the free-tier
   request limit, e.g. 40 for NVIDIA build; 0 disables the throttle).

2. **List and shortlist.**
   `python .claude/skills/pick-factory-model/scripts/rank_models.py --list`
   marks embedding, safety/guard, speech, vision, PII, rerank and code-completion-only
   models as `skip`. From the `cand` lines, shortlist 6–10:
   - coding candidates: large instruct/chat models known for agentic coding and tool use
     (large MoE or dense ≥ ~70B active-equivalent quality);
   - fast candidates: small instruct models (≤ ~30B) for OpenCode's side jobs (titles,
     summaries).
   Skip tiny general models (≤ 12B) for coding, base/completion models and anything
   without chat.

3. **Rank the shortlist.**
   `python .claude/skills/pick-factory-model/scripts/rank_models.py --models a,b,c --samples 3 --out .factory-model-rank.json`
   (the output file is scratch; delete it afterwards or write it to the scratchpad).
   For each model it measures `forced`, `auto` and `loop` tool-call success, the small
   latency, the latency at `--context-tokens` (default 16000), and the estimated task
   time `= turns x latency`. Verdicts:
   - `candidate`: reliability ≥ 0.85, works at 16k context, est. task ≤ 60% of the timeout;
   - `fallback only`: reliable but too slow to be primary;
   - `reject`: empty/invalid arguments, wrong tool, timeouts or HTTP errors.

4. **Choose the lineup.**
   - `MODEL_CODING_PRIMARY`: the strongest `candidate`; among similar ones, prefer
     perfect `loop` scores, then lower 16k latency.
   - `MODEL_CODING_FALLBACKS`: 1–2 other reliable large models, ideally from a different
     vendor/family so one outage does not take all of them down. `fallback only` is fine.
   - `MODEL_FAST`: the fastest small model with full `forced` and `auto` scores. Leave it
     blank if none qualifies; the fast tier then falls back to the coding chain.
   - Never use a model with any `forced` failure (e.g. empty arguments) as primary.

5. **Set prices and limits.**
   - `MODEL_PRICES={"model-id": [usd_per_M_input, usd_per_M_output], ...}` from the
     provider's price page. If the provider is free or has no prices, use nominal figures
     and say so to the user; budgets (`MAX_RUN_BUDGET_USD`) only work with prices set.
   - If the chosen primary's 16k latency × `MAX_TURNS_PER_TASK` is above ~60% of
     `TASK_TIMEOUT_SEC`, raise `TASK_TIMEOUT_SEC` (e.g. 600) rather than cutting turns.
   - Keep `MAX_TOKENS_PER_TASK` ≥ ~18 × 16.5k ≈ 300000 so the cap does not end tasks early.

6. **Verify in the real harness.**
   - `python run_factory.py probe` must show a valid tool call for every configured model.
   - Do one hands-off run on a throwaway copy of `tests/fixtures/py_app` with a bare
     remote (see `tests/conftest.py: make_fixture_repo` for the layout) and a two-sentence
     feature. Pass = every task `DONE`, commits on the bare remote, ledger rows in
     `.factory/ledger.jsonl` attributed to the task keys. Note the per-call latency in the
     `llm_call` events: if it is far above the probe's, the provider is under load; re-probe
     later before the real event.

7. **Report** the ranked table, the lineup with one line of reasoning per role, the `.env`
   lines changed (never the key) and any limit changes.

## Lessons from past selections

- NVIDIA build (Dec 2026): `mistralai/mistral-large-4-1t-a52b` primary (1.6–2.8 s per
  ping, perfect tool calls), fallbacks `nvidia/nemotron-3-ultra-550b-a55b` and
  `moonshotai/kimi-k3.1-pro` (reliable but ~15–20 s per call: 18 calls would blow a 240 s
  task), fast `thinkingmachines/inkling-2-mini`. Rejected: `z-ai/glm-5.3-flash` (timed
  out), `nvidia/nemotron-3.5-lightning-30b-a3b` (empty arguments on forced calls).
- A ping-sized probe under-states real latency: the same primary took 20–96 s per call
  at 16k tokens during a live run the next day. That is why the ranking script measures
  a 16k-token call, and why step 6 exists.
- Some providers reject `stream_options.include_usage`; the proxy already retries
  without it, so this does not disqualify a model.
