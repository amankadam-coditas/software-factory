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
    MAX_FIX_RETRIES: int = 2
    QA_FIX_ROUNDS: int = 3          # builder rounds against failing spec tests in QA
    QA_MAX_ROUNDS: int = 2          # QA passes per HEAD when the gate finds no tests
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
    LEAN_MIN: int = 25          # minutes before the effective freeze
    WRAP_UP_MIN: int = 15
    LOCKDOWN_MIN: int = 8

    # Git
    TARGET_BRANCH: str = "main"
    GIT_REMOTE: str = "origin"
    AUTO_PUSH: bool = True
    GIT_TIMEOUT_SEC: int = 120
    REPORT_BRANCH: str = "forgeline-run-report"   # run trail pushed here; empty disables it
    REPORT_MAX_BYTES: int = 2_000_000             # per log file on the report branch

    # Tests
    INSTALL_TIMEOUT_SEC: int = 300
    FULL_SUITE_MAX_SEC: int = 90
    TEST_TIMEOUT_SEC: int = 600
    VERIFY_BUILD: bool = True       # use the stack's build script as a gate if green at baseline
    BUILD_TIMEOUT_SEC: int = 300

    # Standards checks
    AUTH_DEPENDENCY_NAME: str = ""
    UI_LIBRARY_IMPORT: str = ""
    BRAND_TOKENS_ONLY: bool = False

    # Telemetry
    TELEMETRY_URL: str = ""
    TELEMETRY_API_KEY: str = ""
    TELEMETRY_INTERVAL_SEC: int = 120
    TEAM_NAME: str = ""
    TELEMETRY_FORMAT: str = "json"              # json | status_text | both
    TELEMETRY_FIELD_MAP: dict[str, str] = {}    # snapshot key -> sent key; when set, only these
    TELEMETRY_STATIC_FIELDS: dict[str, Any] = {}    # constant fields added to every JSON payload
    TELEMETRY_EXTRA_HEADERS: dict[str, str] = {}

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
    return Settings()
