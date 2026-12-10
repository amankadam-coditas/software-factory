"""Standards pack compiler and deterministic standards checks.

`load_standards` compiles the pack in `skills/` (event-provided) into rules the pipeline can
put in prompts and a stable `CompiledStandards`. `CHECKS` holds deterministic checks that run
on the final diff; each one is disabled until its setting is configured."""
from __future__ import annotations

import re
from contextvars import ContextVar
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Callable, Literal

import yaml
from pydantic import BaseModel

from ..config import Settings, get_settings

Area = Literal["auth", "ui", "brand", "testing", "api", "general"]
SUMMARY_MAX_CHARS = 1600          # about 400 tokens


class StandardsRule(BaseModel):
    id: str
    area: Area = "general"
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


# ---- pack loader -----------------------------------------------------------------------
_AREA_WORDS: list[tuple[Area, tuple[str, ...]]] = [
    ("auth", ("auth", "login", "permission", "jwt", "session", "credential", "oauth", "bearer")),
    ("brand", ("brand", "colour", "color", "font", "logo", "typograph", "hex", "palette")),
    ("ui", ("component", "button", "design system", "ui ", "layout", "modal", "form field")),
    ("testing", ("test", "coverage", "fixture", "mock")),
    ("api", ("endpoint", "route", "api", "http", "rest", "status code", "response")),
]
_IMPERATIVE = re.compile(
    r"^(must|should|never|always|do not|don't|use|prefer|avoid|ensure|require|declare|wrap|"
    r"import|name|keep|put|add|write|return|follow|apply|protect|validate|log|handle|"
    r"document|reuse|call|set|store|pass|expose)\b", re.IGNORECASE)
_MODAL = re.compile(r"\b(must|should|never|always|do not|don't|required|forbidden)\b", re.IGNORECASE)
_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")


def infer_area(text: str) -> Area:
    low = f"{text.lower()} "
    for area, words in _AREA_WORDS:
        if any(w in low for w in words):
            return area
    return "general"


def _as_list(v: object, default: list[str]) -> list[str]:
    if v is None or v == "":
        return default
    if isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()] or default
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()] or default
    return default


def _parse_dependency(text: str) -> DependencySpec | None:
    """`npm install @org/ui@^2`, `pip install httpx>=0.27`, `git+https://...`, `name@1.2`."""
    t = text.strip().strip("`").strip()
    manager: str | None = None
    m = re.match(r"^(pip3?|npm|pnpm|yarn)\s+(?:install|add|i)\s+(\S+)", t, re.IGNORECASE)
    if m:
        manager = "npm" if m.group(1).lower() in ("npm", "pnpm", "yarn") else "pip"
        t = m.group(2)
    t = t.strip("`").strip()
    if not t or " " in t:
        return None
    if t.startswith(("git+", "git://")) or t.endswith(".git"):
        return DependencySpec(name=t.rsplit("/", 1)[-1].removesuffix(".git"), manager="git",
                              spec=t)
    if t.endswith((".tgz", ".tar.gz", ".zip", ".whl")):
        return DependencySpec(name=PurePosixPath(t).name, manager="tarball", spec=t)
    if manager is None:
        manager = "npm" if t.startswith("@") or "@" in t.lstrip("@") else "pip"
    if manager == "npm":
        i = t.rfind("@")
        if i > 0:
            return DependencySpec(name=t[:i], manager="npm", spec=t[i + 1:])
        return DependencySpec(name=t, manager="npm")
    m2 = re.match(r"^([A-Za-z0-9_.\-\[\]]+)\s*(.*)$", t)
    return DependencySpec(name=m2.group(1), manager="pip", spec=m2.group(2)) if m2 else None


def _compile_markdown(path: Path, rules: list[StandardsRule], deps: list[DependencySpec],
                      counters: dict[str, int]) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    meta: dict = {}
    fm = _FRONT.match(text)
    if fm:
        try:
            meta = yaml.safe_load(fm.group(1)) or {}
        except yaml.YAMLError:
            meta = {}
        text = text[fm.end():]
    file_area = str(meta.get("area", "")).lower() or None
    file_globs = _as_list(meta.get("applies_to"), ["**"])
    heading = ""
    for line in text.splitlines():
        h = _HEADING.match(line)
        if h:
            heading = h.group(2)
            continue
        b = _BULLET.match(line)
        if not b:
            continue
        item = b.group(1).strip()
        if re.search(r"dependenc|install|packages?", heading, re.IGNORECASE):
            d = _parse_dependency(item)
            if d:
                deps.append(d)
            continue
        if not (_IMPERATIVE.match(item) or _MODAL.search(item)):
            continue
        area = file_area if file_area in ("auth", "ui", "brand", "testing", "api", "general") \
            else infer_area(f"{heading} {item}")
        counters[area] = counters.get(area, 0) + 1
        rules.append(StandardsRule(id=f"{area}-{counters[area]:02d}", area=area,  # type: ignore[arg-type]
                                   text=item.rstrip(".") + ".", applies_to=file_globs))


def _compile_yaml(path: Path, rules: list[StandardsRule], deps: list[DependencySpec]) -> str:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    counters: dict[str, int] = {}
    for r in data.get("rules") or []:
        if isinstance(r, str):
            r = {"text": r}
        text = str(r.get("text", "")).strip()
        if not text:
            continue
        area = str(r.get("area") or infer_area(text)).lower()
        if area not in ("auth", "ui", "brand", "testing", "api", "general"):
            area = "general"
        counters[area] = counters.get(area, 0) + 1
        rules.append(StandardsRule(id=str(r.get("id") or f"{area}-{counters[area]:02d}"),
                                   area=area, text=text,  # type: ignore[arg-type]
                                   applies_to=_as_list(r.get("applies_to"), ["**"])))
    for d in data.get("dependencies") or []:
        if isinstance(d, str):
            parsed = _parse_dependency(d)
            if parsed:
                deps.append(parsed)
        elif isinstance(d, dict) and d.get("name"):
            deps.append(DependencySpec(name=str(d["name"]), manager=d.get("manager", "pip"),
                                       spec=str(d.get("spec", ""))))
    return str(data.get("summary") or "")


def _summarize(rules: list[StandardsRule], deps: list[DependencySpec]) -> str:
    if not rules and not deps:
        return ""
    by_area: dict[str, int] = {}
    for r in rules:
        by_area[r.area] = by_area.get(r.area, 0) + 1
    out = [f"{len(rules)} organization rules ({', '.join(f'{a}: {n}' for a, n in sorted(by_area.items()))})."]
    if deps:
        out.append("Required dependencies: " + ", ".join(f"{d.name}{d.spec}" for d in deps) + ".")
    for r in rules:
        line = f"{r.id}: {r.text}"
        if sum(map(len, out)) + len(line) > SUMMARY_MAX_CHARS:
            out.append("...")
            break
        out.append(line)
    return "\n".join(out)


def load_standards(skills_dir: Path) -> CompiledStandards:
    """Compile the pack. `forgeline_rules.yaml` (hand-written on the day) wins; otherwise
    rules come from Markdown bullets. Directories starting with `_` are not read."""
    skills_dir = Path(skills_dir)
    if not skills_dir.is_dir():
        return CompiledStandards()
    rules: list[StandardsRule] = []
    deps: list[DependencySpec] = []
    summary = ""
    yml = skills_dir / "forgeline_rules.yaml"
    if yml.exists():
        summary = _compile_yaml(yml, rules, deps)
    else:
        counters: dict[str, int] = {}
        for md in sorted(skills_dir.glob("*.md")):
            if md.name.lower() == "readme.md":
                continue
            _compile_markdown(md, rules, deps, counters)
    seen: set[str] = set()
    uniq = []
    for r in rules:
        if r.id not in seen:
            seen.add(r.id)
            uniq.append(r)
    return CompiledStandards(rules=uniq, dependencies=deps,
                             summary=summary[:SUMMARY_MAX_CHARS] or _summarize(uniq, deps))


def _match(path: str, pattern: str) -> bool:
    return pattern in ("**", "*") or fnmatch(path, pattern) or fnmatch(path, pattern.replace("**/", ""))


def rules_for(files: list[str], standards: CompiledStandards) -> list[StandardsRule]:
    return [r for r in standards.rules
            if any(_match(f, p) for f in files for p in r.applies_to)]


# ---- diff helpers ----------------------------------------------------------------------
@dataclass
class AddedLine:
    file: str
    line: int
    text: str


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def added_lines(diff: str) -> list[AddedLine]:
    """Every added line of a unified diff with its file and new line number."""
    out: list[AddedLine] = []
    file, n = "", 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            p = raw[4:].strip()
            file = "" if p == "/dev/null" else (p[2:] if p.startswith("b/") else p)
            continue
        if raw.startswith("--- ") or raw.startswith("diff --git"):
            continue
        m = _HUNK.match(raw)
        if m:
            n = int(m.group(1))
            continue
        if not file:
            continue
        if raw.startswith("+"):
            out.append(AddedLine(file, n, raw[1:]))
            n += 1
        elif raw.startswith("-"):
            continue
        else:
            n += 1
    return out


# ---- deterministic checks ----------------------------------------------------------------
Check = Callable[[str, Path], list[Finding]]
_ACTIVE: ContextVar[Settings | None] = ContextVar("standards_settings", default=None)


def _cfg() -> Settings:
    return _ACTIVE.get() or get_settings()


_ROUTE = re.compile(r"^\s*@\w+(?:\.\w+)*\.(get|post|put|patch|delete|head|options|route|api_route)\s*\(")


def check_auth_dependency(diff: str, repo: Path) -> list[Finding]:
    """New Python route handlers must declare the auth dependency named in AUTH_DEPENDENCY_NAME,
    on the route, in the signature, or on the file's router."""
    name = _cfg().AUTH_DEPENDENCY_NAME.strip()
    if not name:
        return []
    by_file: dict[str, list[AddedLine]] = {}
    for a in added_lines(diff):
        if a.file.endswith(".py"):
            by_file.setdefault(a.file, []).append(a)
    findings: list[Finding] = []
    for file, lines in by_file.items():
        try:
            whole = (Path(repo) / file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            whole = ""
        router_level = bool(re.search(rf"dependencies\s*=\s*\[[^\]]*\b{re.escape(name)}\b", whole))
        i = 0
        while i < len(lines):
            if not _ROUTE.match(lines[i].text):
                i += 1
                continue
            start, window, depth, seen_def = lines[i], [], 0, False
            j = i
            while j < len(lines) and lines[j].line - start.line <= 20:
                t = lines[j].text
                window.append(t)
                if re.match(r"^\s*(async\s+)?def\s", t):
                    seen_def = True
                if seen_def:
                    depth += t.count("(") - t.count(")")
                    if depth <= 0 and t.rstrip().endswith(":"):
                        break
                j += 1
            if not router_level and name not in "\n".join(window):
                findings.append(Finding(
                    rule_id="auth-dependency", file=file, line=start.line, severity="BLOCKER",
                    message=f"route handler does not declare the auth dependency `{name}`"))
            i = max(j + 1, i + 1)
    return findings


_RAW_ELEMENT = re.compile(r"<(button|input|select)\b")


def check_ui_library(diff: str, repo: Path) -> list[Finding]:
    """New JSX must use the UI library's components, not raw form elements."""
    lib = _cfg().UI_LIBRARY_IMPORT.strip()
    if not lib:
        return []
    out = []
    for a in added_lines(diff):
        if a.file.endswith((".jsx", ".tsx")):
            m = _RAW_ELEMENT.search(a.text)
            if m:
                out.append(Finding(
                    rule_id="ui-library", file=a.file, line=a.line, severity="BLOCKER",
                    message=f"raw <{m.group(1)}> used; use the component from `{lib}`"))
    return out


_HEX = re.compile(r"(?<![\w&/#])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})\b(?!-)")


def check_brand_tokens(diff: str, repo: Path) -> list[Finding]:
    """New CSS/JSX must use brand tokens, never literal hex colours."""
    if not _cfg().BRAND_TOKENS_ONLY:
        return []
    out = []
    for a in added_lines(diff):
        if not a.file.endswith((".css", ".scss", ".sass", ".less", ".jsx", ".tsx")):
            continue
        for m in _HEX.finditer(a.text):
            before = a.text[:m.start()]
            # In stylesheets a hex value follows a colon; a bare `#abc` is an id selector.
            if a.file.endswith((".css", ".scss", ".sass", ".less")) and ":" not in before \
                    and "(" not in before and "," not in before:
                continue
            out.append(Finding(rule_id="brand-tokens", file=a.file, line=a.line,
                               severity="BLOCKER",
                               message=f"hex colour {m.group(0)} used; use a brand token"))
            break
    return out


CHECKS: list[Check] = [check_auth_dependency, check_ui_library, check_brand_tokens]


def run_checks(diff: str, repo: Path, settings: Settings | None = None) -> list[Finding]:
    token = _ACTIVE.set(settings) if settings is not None else None
    try:
        out: list[Finding] = []
        for check in CHECKS:
            out += check(diff, repo)
        return out
    finally:
        if token is not None:
            _ACTIVE.reset(token)
