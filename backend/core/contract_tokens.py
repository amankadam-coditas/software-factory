"""Identifiers from a feature or change request that must appear verbatim (invariant 3)."""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import BaseModel

from ..models import ContractToken

HTTP_VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
HTTP_WORDS = re.compile(r"\b(status|http|https|code|return|returns|returned|respond|responds|"
                        r"response|error|errors|reply|replies|ok|created|accepted|no content|"
                        r"bad request|unauthori[sz]ed|forbidden|not found|conflict|"
                        r"unprocessable|server error|redirect)\b", re.IGNORECASE)

_BACKTICK = re.compile(r"`([^`\n]{1,120})`")
_DQUOTE = re.compile(r"[\"“]([^\"“”\n]{1,120})[\"”]")
_SQUOTE = re.compile(r"(?<![A-Za-z0-9])'([^'\n]{1,80})'(?![A-Za-z0-9])")
_VERB_PATH = re.compile(r"\b(" + "|".join(HTTP_VERBS) + r")\s+(/[A-Za-z0-9_\-./{}:<>]*)")
_URL_PATH = re.compile(r"(?<![\w./:\\-])(/[A-Za-z0-9_\-{}:<>]+(?:/[A-Za-z0-9_\-{}:<>.]+)*/?)")
_FILE = re.compile(r"(?<![\w/.-])((?:[\w\-]+/)*[\w\-]+\.(?:py|js|jsx|ts|tsx|mjs|cjs|json|"
                   r"ya?ml|toml|md|css|scss|html|sql|sh|ini|cfg|env|txt))\b")
_FLAG = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")
_STATUS = re.compile(r"\b([1-5]\d\d)\b")
_SNAKE = re.compile(r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b")
_CAMEL = re.compile(r"\b([a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+)\b")
_PASCAL = re.compile(r"\b([A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+)\b")
_CAPS = re.compile(r"\b([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[A-Z]{4,}[0-9]*)\b")

# Words that look like identifiers but are prose, product names or generic acronyms.
STOP_WORDS = {
    # prose
    "the", "and", "for", "with", "that", "this", "from", "into", "when", "then", "given",
    "should", "must", "will", "each", "every", "only", "also", "not", "are", "was", "has",
    "have", "can", "use", "add", "new", "user", "users", "feature", "request", "value",
    "true", "false", "none", "null", "yes", "no", "e.g", "i.e", "etc",
    # product and tech names that never appear verbatim in a diff
    "javascript", "typescript", "github", "gitlab", "bitbucket", "postgresql", "mysql",
    "mongodb", "fastapi", "nodejs", "openapi", "youtube", "linkedin", "iphone", "macos",
    "ios", "powershell", "wordpress", "devops", "oauth", "graphql", "nextjs", "vuejs",
    "reactjs", "sqlite", "redis", "docker", "kubernetes", "pytest", "vitest", "jest",
    "openai", "chatgpt", "jsonschema", "readme", "todo", "fixme", "note",
    # generic acronyms
    "http", "https", "json", "html", "rest", "crud", "uuid", "yaml", "toml", "utf8",
    "ascii", "html5", "auth", "jwt", "api", "apis", "url", "uri", "sql", "csv", "xml",
}
_MIN_LEN = 2


class CoverageReport(BaseModel):
    present: list[str] = []
    missing: list[str] = []

    @property
    def complete(self) -> bool:
        return not self.missing


def _keep(token: str) -> bool:
    t = token.strip()
    if len(t) < _MIN_LEN:
        return False
    if t.lower() in STOP_WORDS:
        return False
    return not t.isdigit() or len(t) == 3


def extract(text: str, source: str = "feature") -> list[ContractToken]:
    """Collect identifiers that must be used character for character, in order of first
    appearance, without duplicates. Each records its kind and source."""
    found: list[tuple[int, str, str]] = []   # (position, token, kind)

    def add(pos: int, token: str, kind: str) -> None:
        token = token.strip()
        if kind in ("url_path", "file", "endpoint"):
            token = token.rstrip(".,;:)")
        if _keep(token):
            found.append((pos, token, kind))

    spans = [(m.start(), m.group(1)) for m in _BACKTICK.finditer(text)]
    for pos, span in spans:
        add(pos, span, "code")
    # Quotes inside backticks are already covered; prose quotes are error strings, labels.
    unticked = _BACKTICK.sub(lambda m: " " * len(m.group(0)), text)
    for rx in (_DQUOTE, _SQUOTE):
        for m in rx.finditer(unticked):
            add(m.start(), m.group(1), "string")

    # Identifier-level extraction runs on the whole text, backtick contents included, so
    # `create_user(name)` also yields create_user.
    for m in _VERB_PATH.finditer(text):
        add(m.start(), f"{m.group(1)} {m.group(2)}", "endpoint")
    for m in _URL_PATH.finditer(text):
        add(m.start(), m.group(1), "url_path")
    file_spans = []
    for m in _FILE.finditer(text):
        file_spans.append((m.start(), m.end()))
        add(m.start(), m.group(1), "file")
    for m in _FLAG.finditer(text):
        add(m.start(), m.group(1), "flag")
    for m in _STATUS.finditer(text):
        window = text[max(0, m.start() - 40): m.end() + 40]
        if HTTP_WORDS.search(window):
            add(m.start(), m.group(1), "status_code")
    for rx, kind in ((_SNAKE, "snake_case"), (_CAMEL, "camelCase"), (_PASCAL, "PascalCase"),
                     (_CAPS, "ALL_CAPS")):
        for m in rx.finditer(text):
            if any(a <= m.start() and m.end() <= b for a, b in file_spans):
                continue  # part of a file name, which is a token on its own
            add(m.start(), m.group(1), kind)

    seen: set[str] = set()
    out: list[ContractToken] = []
    for _, token, kind in sorted(found, key=lambda x: x[0]):
        if token in seen:
            continue
        seen.add(token)
        out.append(ContractToken(token=token, kind=kind, source=source))
    return out


def added_lines(diff: str) -> str:
    return "\n".join(line[1:] for line in diff.splitlines()
                     if line.startswith("+") and not line.startswith("+++"))


def _present(token: ContractToken, haystacks: list[str], files: list[str]) -> bool:
    if token.kind == "file" and any(f == token.token or f.endswith("/" + token.token)
                                    for f in files):
        return True
    if any(token.token in h for h in haystacks):
        return True
    call = re.fullmatch(r"([A-Za-z_][\w.]*)\((.*)\)", token.token)
    if token.kind == "code" and call:
        # `multiply(a, b)` names a callable; annotations may sit between the arguments,
        # so the name with an opening parenthesis and each argument name must be there.
        name, args = call.group(1), [a.strip().split(":")[0].split("=")[0].strip()
                                     for a in call.group(2).split(",") if a.strip()]
        for h in haystacks:
            if f"{name}(" in h and all(re.search(rf"\b{re.escape(a)}\b", h) for a in args
                                       if re.fullmatch(r"\w+", a)):
                return True
    if token.kind == "endpoint":
        # Frameworks spell routes as decorators: GET /api/x -> @app.get("/api/x").
        verb, _, path = token.token.partition(" ")
        route = re.sub(r"\{[^}]*\}|<[^>]*>|:\w+", "", path)
        for h in haystacks:
            if path in h or (route and route in h):
                if re.search(rf"\b{verb}\b", h, re.IGNORECASE):
                    return True
    return False


def coverage(tokens: list[ContractToken], diff: str, repo: Path,
             changed_files: list[str]) -> CoverageReport:
    """A token is present when it appears in the diff's added lines or in any changed file."""
    haystacks = [added_lines(diff)]
    for rel in changed_files:
        p = Path(repo) / rel
        try:
            if p.is_file() and p.stat().st_size < 2_000_000:
                haystacks.append(p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    rep = CoverageReport()
    for t in tokens:
        (rep.present if _present(t, haystacks, changed_files) else rep.missing).append(t.token)
    return rep


def missing_from(tokens: list[ContractToken] | list[str], text: str) -> list[str]:
    """Tokens that do not appear verbatim in `text` (used to check a plan's contracts)."""
    names = [t.token if isinstance(t, ContractToken) else t for t in tokens]
    return [n for n in names if n not in text]
