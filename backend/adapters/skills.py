"""Standards pack compiler.

M4 ships the stable compiled format and rule filtering; the loader that reads the pack
in `skills/` and the deterministic checks registry arrive in M6."""
from __future__ import annotations

from fnmatch import fnmatch
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel


class StandardsRule(BaseModel):
    id: str
    area: Literal["auth", "ui", "brand", "testing", "api", "general"] = "general"
    text: str
    applies_to: list[str] = ["**"]


class DependencySpec(BaseModel):
    name: str
    manager: Literal["pip", "npm", "git", "tarball"] = "pip"
    spec: str = ""          # version range, URL or path


class CompiledStandards(BaseModel):
    rules: list[StandardsRule] = []
    dependencies: list[DependencySpec] = []
    summary: str = ""


class Finding(BaseModel):
    rule_id: str
    file: str
    line: int = 0
    message: str
    severity: Literal["BLOCKER", "WARNING"] = "WARNING"


def load_standards(skills_dir: Path) -> CompiledStandards:
    """M4: no pack compiler yet, so the run proceeds without standards (M6 fills this in)."""
    return CompiledStandards()


def _match(path: str, pattern: str) -> bool:
    return pattern in ("**", "*") or fnmatch(path, pattern) or fnmatch(path, pattern.replace("**/", ""))


def rules_for(files: list[str], standards: CompiledStandards) -> list[StandardsRule]:
    return [r for r in standards.rules
            if any(_match(f, p) for f in files for p in r.applies_to)]


Check = Callable[[str, Path], list[Finding]]
CHECKS: list[Check] = []


def run_checks(diff: str, repo: Path) -> list[Finding]:
    out: list[Finding] = []
    for check in CHECKS:
        out += check(diff, repo)
    return out
