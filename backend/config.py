"""Runtime configuration. Every event-provided value comes from `.env` only."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from typing import Any

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8",
                                      extra="ignore", case_sensitive=False)

    # Server
    PROXY_PORT: int = 8000
    OPENCODE_VERSION: str = ""
    OPENCODE_BIN: str = ""

    # Upstream provider
    UPSTREAM_BASE_URL: str = "https://integrate.api.nvidia.com/v1"
    UPSTREAM_API_KEY: str = ""
    UPSTREAM_EXTRA_HEADERS: dict[str, str] = {}
    UPSTREAM_RPM: int = 0
    MAX_RETRIES_BEFORE_FALLBACK: int = 2
    UPSTREAM_TIMEOUT_SEC: int = 180

    # Models
    MODEL_CODING_PRIMARY: str = ""
    MODEL_CODING_FALLBACKS: str = ""
    MODEL_FAST: str = ""
    MODEL_PRICES: dict[str, list[float]] = {}

    # Budgets and limits
    MAX_RUN_BUDGET_USD: float = 2.50
    RESERVE_FOR_CR_USD: float = 0.50
    MAX_TURNS_PER_TASK: int = 18
    MAX_TOKENS_PER_TASK: int = 80000
    TASK_TIMEOUT_SEC: int = 240
    PLAN_TIMEOUT_SEC: int = 480             # planning reads the whole repo; it needs longer
    PLAN_REPAIR_ATTEMPTS: int = 2           # planner retries after a rejected plan
    MAX_FIX_RETRIES: int = 2
    QA_FIX_ROUNDS: int = 3          # builder rounds against failing spec tests in QA
    QA_MAX_ROUNDS: int = 2          # QA passes per HEAD when the gate finds no tests
    README_TASK: bool = True        # plan ends with a docs task that updates the README
    PROMPT_ARG_MAX_CHARS: int = 8000
    DIFF_TOLERANCE_FILES: int = 2
    ERROR_EXCERPT_MAX_LINES: int = 80
    SYMBOL_MAP_MAX_TOKENS: int = 2500

    # Deadline
    CODE_FREEZE_AT: datetime | None = None
    SAFETY_MARGIN_MIN: int = 5
    RESERVE_FOR_CR_MIN: int = 20
    CR_EXPECTED: bool = True
    CR_INTERRUPT_WINDOW_SEC: int = 60
    CR_POLL_URL: str = ""
    GITHUB_ISSUES: bool = True              # new open issues in the target repo become CRs
    GITHUB_ISSUES_POLL_SEC: int = 30
    GITHUB_ISSUES_INCLUDE_EXISTING: bool = False    # also build issues open at run start
    GITHUB_ISSUES_MAX: int = 50             # issues read per poll
    LEAN_MIN: int = 25          # minutes before the effective freeze
    WRAP_UP_MIN: int = 15
    LOCKDOWN_MIN: int = 8

    # Git
    TARGET_BRANCH: str = "main"
    GIT_REMOTE: str = "origin"
    AUTO_PUSH: bool = True
    GIT_TIMEOUT_SEC: int = 120
    CLONE_TIMEOUT_SEC: int = 300
    REPORT_BRANCH: str = "forgeline-run-report"   # run trail pushed here; empty disables it
    REPORT_MAX_BYTES: int = 2_000_000             # per log file on the report branch
    # Run trail committed to the target branch (judged from main): logs, prompts and agent
    # output under TRAIL_DIR, plus a generated TRAIL_DOC. Empty TRAIL_DIR disables it.
    TRAIL_DIR: str = "factory-logs"
    TRAIL_DOC: str = "FACTORY.md"
    TRAIL_FILE_MAX_BYTES: int = 1_000_000         # newest part of each file
    TRAIL_MAX_BYTES: int = 20_000_000             # whole trail; oldest agent logs dropped first

    # Tests
    INSTALL_TIMEOUT_SEC: int = 300
    PNPM_STRICT_DEP_BUILDS: bool = False    # false: skipped build scripts warn, as in pnpm 10
    FULL_SUITE_MAX_SEC: int = 90
    TEST_TIMEOUT_SEC: int = 600
    VERIFY_BUILD: bool = True       # use the stack's build script as a gate if green at baseline
    BUILD_TIMEOUT_SEC: int = 300
    # Real-browser check of the running app before the trail is committed (warnings only)
    BROWSER_CHECK: bool = True
    BROWSER_CHANNEL: str = "chrome"     # installed Chrome; empty = Playwright's own Chromium
    BROWSER_START_TIMEOUT_SEC: int = 120    # dev servers up and serving HTML
    BROWSER_PAGE_TIMEOUT_SEC: int = 20
    BROWSER_MAX_PAGES: int = 6
    BROWSER_PREPARE: bool = True        # .env from .env.example, db:up, db:reset or migrate+seed
    BROWSER_PREP_TIMEOUT_SEC: int = 240     # per preparation script
    BROWSER_LOGIN_EMAIL: str = ""       # empty: taken from "email / password" in README or seed
    BROWSER_LOGIN_PASSWORD: str = ""

    # Standards checks
    AUTH_DEPENDENCY_NAME: str = ""
    UI_LIBRARY_IMPORT: str = ""
    BRAND_TOKENS_ONLY: bool = False
    # Agent rules a UI library ships inside its package, found after install. Globs are
    # relative to the repo root and to each package root; comma separated; empty disables.
    UI_KIT_RULES_GLOB: str = ("node_modules/@*/*/agents/llms.txt,node_modules/@*/*/agents/rules.md,"
                              "node_modules/*/agents/llms.txt,node_modules/*/agents/rules.md")
    UI_KIT_EXCERPT_CHARS: int = 4500    # of each rules file, quoted in UI prompts

    # Telemetry
    TELEMETRY_URL: str = ""
    TELEMETRY_API_KEY: str = ""
    TELEMETRY_INTERVAL_SEC: int = 60
    TEAM_NAME: str = ""
    TELEMETRY_FORMAT: str = "json"      # json | status_text | both | factory_floor
    TELEMETRY_MIN_GAP_SEC: float = 2.5  # factory_floor: at most 24 POSTs a minute (limit 30)
    TELEMETRY_FIELD_MAP: dict[str, str] = {}    # snapshot key -> sent key; when set, only these
    TELEMETRY_STATIC_FIELDS: dict[str, Any] = {}    # constant fields added to every JSON payload
    TELEMETRY_EXTRA_HEADERS: dict[str, str] = {}

    # Documents loaded in the control room (problem statement, change requests)
    DOC_MAX_BYTES: int = 10_000_000
    DOC_MAX_CHARS: int = 20000

    # Autonomy
    DARK_FACTORY_MODE: bool = True
    ESCALATION_TIMEOUT_SEC: int = 90

    @field_validator("CODE_FREEZE_AT", mode="before")
    @classmethod
    def _empty_freeze(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v

    @field_validator("UPSTREAM_EXTRA_HEADERS", "MODEL_PRICES", "TELEMETRY_FIELD_MAP",
                     "TELEMETRY_STATIC_FIELDS", "TELEMETRY_EXTRA_HEADERS", mode="before")
    @classmethod
    def _empty_json(cls, v):
        if isinstance(v, str) and not v.strip():
            return {}
        return v

    @property
    def coding_chain(self) -> list[str]:
        chain = [self.MODEL_CODING_PRIMARY] if self.MODEL_CODING_PRIMARY else []
        chain += [m.strip() for m in self.MODEL_CODING_FALLBACKS.split(",") if m.strip()]
        return chain

    @property
    def fast_chain(self) -> list[str]:
        chain = [self.MODEL_FAST] if self.MODEL_FAST else []
        # The fast tier falls back to the coding chain so a dead fast model never blocks a run.
        return chain + [m for m in self.coding_chain if m not in chain]

    def chain_for(self, tier: str) -> list[str]:
        return self.fast_chain if tier == "fast" else self.coding_chain


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    apply_process_env(s)
    return s


def apply_process_env(s: Settings) -> None:
    """Settings that act through the environment of every child (scout installs, agents,
    test runs, dev servers). pnpm 11 fails an install over skipped dependency build scripts
    that pnpm 10 only warns about; the target repo is written for pnpm 10."""
    import os
    if not s.PNPM_STRICT_DEP_BUILDS:
        os.environ.setdefault("pnpm_config_strict_dep_builds", "false")
