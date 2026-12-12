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


CheckKind = Literal["require_pattern", "forbid_pattern", "require_import", "forbid_import"]


class PackCheck(BaseModel):
    """A machine-checkable rule from the pack (a ```forgeline-checks block or `checks:`)."""
    id: str
    kind: CheckKind
    files: str = "**"                 # glob; braces allowed: "src/**/*.{tsx,jsx}"
    pattern: str                      # regex, or a module name for the *_import kinds
    when: str | None = None           # regex: only check files whose added lines match it
    severity: Literal["BLOCKER", "WARNING"] = "BLOCKER"
    message: str = ""
    area: Area = "general"


class CompiledStandards(BaseModel):
    rules: list[StandardsRule] = []
    dependencies: list[DependencySpec] = []
    summary: str = ""
    checks: list[PackCheck] = []
    warnings: list[str] = []          # pack problems that were skipped, for preflight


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


_CHECKS_BLOCK = re.compile(r"^```\s*forgeline-checks\s*\n(.*?)^```", re.DOTALL | re.MULTILINE)


def _parse_checks(data: object, source: str, checks: list[PackCheck],
                  warnings: list[str]) -> None:
    if data is None:
        return
    if not isinstance(data, list):
        warnings.append(f"{source}: checks must be a list")
        return
    for i, item in enumerate(data, 1):
        try:
            c = PackCheck.model_validate({"id": f"check-{len(checks) + 1:02d}", **item})
            re.compile(c.pattern if c.kind.endswith("pattern") else re.escape(c.pattern))
            if c.when:
                re.compile(c.when)
        except Exception as e:  # noqa: BLE001 - a bad check is skipped, never fatal
            warnings.append(f"{source}: check {i} skipped: {str(e).splitlines()[0][:160]}")
            continue
        checks.append(c)


def _compile_markdown(path: Path, rules: list[StandardsRule], deps: list[DependencySpec],
                      counters: dict[str, int], checks: list[PackCheck] | None = None,
                      warnings: list[str] | None = None) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    for block in _CHECKS_BLOCK.finditer(text):
        try:
            _parse_checks(yaml.safe_load(block.group(1)), path.name,
                          checks if checks is not None else [],
                          warnings if warnings is not None else [])
        except yaml.YAMLError as e:
            if warnings is not None:
                warnings.append(f"{path.name}: forgeline-checks block is not valid YAML: "
                                f"{str(e).splitlines()[0][:160]}")
    text = _CHECKS_BLOCK.sub("", text)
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


def _compile_yaml(path: Path, rules: list[StandardsRule], deps: list[DependencySpec],
                  checks: list[PackCheck] | None = None,
                  warnings: list[str] | None = None) -> str:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    _parse_checks(data.get("checks"), path.name, checks if checks is not None else [],
                  warnings if warnings is not None else [])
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
    checks: list[PackCheck] = []
    warnings: list[str] = []
    summary = ""
    yml = skills_dir / "forgeline_rules.yaml"
    if yml.exists():
        summary = _compile_yaml(yml, rules, deps, checks, warnings)
    else:
        counters: dict[str, int] = {}
        # Packs often arrive as one folder per skill (`potato-auth/SKILL.md`): read nested
        # Markdown too, skipping any folder below the pack root whose name starts with `_`.
        for md in sorted(skills_dir.rglob("*.md")):
            rel = md.relative_to(skills_dir).parts
            if md.name.lower() == "readme.md" or any(x.startswith((".", "_")) for x in rel[:-1]):
                continue
            try:
                _compile_markdown(md, rules, deps, counters, checks, warnings)
            except OSError as e:
                warnings.append(f"{md.name}: unreadable: {e}")
    seen: set[str] = set()
    uniq = []
    for r in rules:
        if r.id not in seen:
            seen.add(r.id)
            uniq.append(r)
    seen_checks: set[str] = set()
    uniq_checks = []
    for c in checks:
        if c.id in seen_checks:
            warnings.append(f"duplicate check id {c.id}; the first one wins")
            continue
        seen_checks.add(c.id)
        uniq_checks.append(c)
    return CompiledStandards(rules=uniq, dependencies=deps,
                             summary=summary[:SUMMARY_MAX_CHARS] or _summarize(uniq, deps),
                             checks=uniq_checks, warnings=warnings)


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


def _expand_braces(pattern: str) -> list[str]:
    m = re.search(r"\{([^{}]*)\}", pattern)
    if not m:
        return [pattern]
    return [x for alt in m.group(1).split(",")
            for x in _expand_braces(pattern[:m.start()] + alt + pattern[m.end():])]


def glob_match(path: str, pattern: str) -> bool:
    return any(_match(path, p) for p in _expand_braces(pattern))


def _import_regex(module: str) -> re.Pattern[str]:
    m = re.escape(module)
    return re.compile(rf"(^\s*(from|import)\s+{m}(\.|\s|$)|from\s+['\"]{m}(/[^'\"]*)?['\"]|"
                      rf"require\(\s*['\"]{m}(/[^'\"]*)?['\"]\s*\)|"
                      rf"import\s+['\"]{m}(/[^'\"]*)?['\"])")


def check_pack_rules(diff: str, repo: Path, checks: list[PackCheck]) -> list[Finding]:
    """Run the pack's own checks on the added lines (forbid_*) or on the whole changed file
    (require_*). A `when` regex limits a check to files whose added lines match it."""
    if not checks:
        return []
    by_file: dict[str, list[AddedLine]] = {}
    for a in added_lines(diff):
        by_file.setdefault(a.file, []).append(a)
    out: list[Finding] = []
    for c in checks:
        rx = _import_regex(c.pattern) if c.kind.endswith("import") else re.compile(c.pattern)
        when = re.compile(c.when) if c.when else None
        for file, lines in by_file.items():
            if not glob_match(file, c.files):
                continue
            trigger = next((a for a in lines if when.search(a.text)), None) if when else lines[0]
            if trigger is None:
                continue
            msg = c.message or (f"must use `{c.pattern}`" if c.kind.startswith("require")
                                else f"must not use `{c.pattern}`")
            if c.kind.startswith("forbid"):
                hits = [a for a in lines if rx.search(a.text)]
                for a in hits[:5]:
                    out.append(Finding(rule_id=c.id, file=file, line=a.line, severity=c.severity,
                                       message=msg))
            else:
                try:
                    whole = (Path(repo) / file).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if not rx.search(whole):
                    out.append(Finding(rule_id=c.id, file=file, line=trigger.line,
                                       severity=c.severity, message=msg))
    return out


def run_checks(diff: str, repo: Path, settings: Settings | None = None,
               standards: CompiledStandards | None = None) -> list[Finding]:
    token = _ACTIVE.set(settings) if settings is not None else None
    try:
        out: list[Finding] = []
        for check in CHECKS:
            out += check(diff, repo)
        if standards is not None:
            out += check_pack_rules(diff, repo, standards.checks)
        return out
    finally:
        if token is not None:
            _ACTIVE.reset(token)


# ---- UI library agent rules ------------------------------------------------------------
UI_KIT_FILES = ["**/*.tsx", "**/*.jsx", "**/*.css", "**/*.scss", "**/*.vue", "**/*.svelte"]


@dataclass
class UiKit:
    package: str          # npm package name, read from the path
    rules_path: str       # repo-relative, "/" separated
    full_path: str        # sibling llms-full.txt, or "" when absent
    root: str             # package root the library was found under, "." for the top
    docs_dir: str = ""    # agents/ folder with per-component docs (components/, templates/)


def _package_of(rel: PurePosixPath) -> str:
    parts = rel.parts
    i = max(k for k, p in enumerate(parts) if p == "node_modules")
    name = parts[i + 1]
    return f"{name}/{parts[i + 2]}" if name.startswith("@") else name


def find_ui_kits(repo: Path, roots: list[str], settings: Settings | None = None) -> list[UiKit]:
    """UI libraries whose installed package ships agent rules, one per package name.
    Looked up under the repo root and every package root, after install."""
    cfg = settings or _cfg()
    globs = [g.strip() for g in cfg.UI_KIT_RULES_GLOB.split(",") if g.strip()]
    repo = Path(repo)
    out: dict[str, UiKit] = {}
    for root in dict.fromkeys(["."] + [r or "." for r in roots]):
        base = repo / root
        for g in globs:
            try:
                hits = sorted(base.glob(g))
            except (OSError, ValueError):
                continue
            for hit in hits:
                if not hit.is_file():
                    continue
                rel = PurePosixPath(hit.relative_to(repo).as_posix())
                pkg = _package_of(rel)
                if pkg in out:
                    continue
                fulls = [hit.with_name("llms-full.txt"),
                         *sorted(hit.parent.glob("*-full.md")),
                         *sorted(hit.parent.glob("*-full.txt"))]
                full = next((f for f in fulls if f.is_file()), None)
                comps = hit.parent / "components"
                out[pkg] = UiKit(package=pkg, rules_path=str(rel),
                                 full_path=(full.relative_to(repo).as_posix() if full else ""),
                                 root=root,
                                 docs_dir=(rel.parent.as_posix() if comps.is_dir()
                                           or (hit.parent / "templates").is_dir() else ""))
    return list(out.values())


def ui_kit_rule(kit: UiKit, repo: Path, n: int, excerpt_chars: int) -> StandardsRule:
    try:
        excerpt = (Path(repo) / kit.rules_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        excerpt = ""
    excerpt = excerpt.strip()
    if len(excerpt) > excerpt_chars:
        excerpt = excerpt[:excerpt_chars].rstrip() + "\n[... read the file for the rest]"
    full = (f" The complete reference `{kit.full_path}` is large: search it for what you "
            f"need, do not read it whole." if kit.full_path else "")
    docs = (f" Before using a component, read its page in `{kit.docs_dir}/components/` "
            f"(for example `button.md`); for a whole screen start from "
            f"`{kit.docs_dir}/templates/`." if kit.docs_dir else "")
    text = (f"Every screen uses the UI library `{kit.package}`; new screens must too. Before "
            f"writing or changing any screen, read its agent rules: `{kit.rules_path}`.{docs}"
            f"{full} "
            f"Build screens from its components and their documented props only. Never "
            f"restyle its components: no className, style or CSS overrides on them; do "
            f"layout with its layout props or your own wrapper elements; no other UI library.")
    if excerpt:
        text += f"\nIts rules file begins:\n{excerpt}"
    prefix = "" if kit.root in ("", ".") else kit.root.rstrip("/") + "/"
    return StandardsRule(id=f"UI-KIT-{n}", area="ui", text=text,
                         applies_to=[prefix + g for g in UI_KIT_FILES])


def with_ui_kits(standards: CompiledStandards, repo: Path, roots: list[str],
                 settings: Settings | None = None) -> tuple[CompiledStandards, list[UiKit]]:
    """`standards` plus one `ui` rule per UI library that ships agent rules, and a WARNING
    check against raw form elements in new screens. Idempotent."""
    cfg = settings or _cfg()
    kits = find_ui_kits(repo, roots, cfg)
    if not kits:
        return standards, []
    have = {r.id for r in standards.rules}
    new = [ui_kit_rule(k, repo, i, cfg.UI_KIT_EXCERPT_CHARS) for i, k in enumerate(kits, 1)]
    new = [r for r in new if r.id not in have]
    rules = list(standards.rules) + new
    checks = list(standards.checks)
    if not any(c.id == "ui-kit-raw-element" for c in checks):
        checks.append(PackCheck(
            id="ui-kit-raw-element", kind="forbid_pattern", files="**/*.{tsx,jsx}",
            pattern=r"<(button|input|select|textarea|table)\b", severity="WARNING", area="ui",
            message="raw HTML control in a screen; use the UI library's component: "
                    + ", ".join(k.package for k in kits)))
    note = "UI libraries with agent rules: " + ", ".join(
        f"{k.package} ({k.rules_path})" for k in kits) + ". Plan screens with them."
    summary = (standards.summary + "\n" + note).strip() if standards.summary else \
        (_summarize(rules, standards.dependencies) + "\n" + note).strip()
    return standards.model_copy(update={"rules": rules, "checks": checks,
                                        "summary": summary}), kits
