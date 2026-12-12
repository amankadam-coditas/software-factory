"""The factory's own real-browser check: start the app's dev servers, open the web app in a
headless browser, click through its links and the pages the spec names, screenshot each,
and record console errors, page errors and which spec test ids are on screen.

Findings are warnings for the trail (`.factory/BROWSER_REPORT.json`, `.factory/screens/`);
they never block a push. Every server started here is killed as a tree when the check ends."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path
from typing import Any, Callable

import httpx

from ..config import Settings
from ..models import BrowserPage, BrowserReport, ContractToken, Event
from .proc import ProcessTree, spawn_kwargs

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_URL = re.compile(r"https?://(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0):(\d{2,5})")
_TESTID = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$")
_SKIP_DIRS = {"node_modules", ".git", ".factory", "dist", "build", "factory-logs"}


def spec_targets(tokens: list[ContractToken]) -> tuple[list[str], list[str]]:
    """(page routes, test ids) named by the spec: url paths outside /api, kebab-case ids."""
    routes, ids = [], []
    for t in tokens:
        tok = t.token.strip()
        if t.kind == "url_path" and tok.startswith("/") and not tok.startswith("/api") \
                and "{" not in tok and ":" not in tok and tok not in routes:
            routes.append(tok)
        elif t.kind in ("code", "string") and _TESTID.match(tok) and tok not in ids:
            ids.append(tok)
    return routes, ids


def dev_commands(repo: Path) -> list[tuple[Path, list[str]]]:
    """(cwd, command) for the dev servers: the root `dev` script if there is one, else each
    workspace package's `dev` (or `start`) script."""
    repo = Path(repo)
    pm = "pnpm" if (repo / "pnpm-lock.yaml").exists() else \
        "yarn" if (repo / "yarn.lock").exists() else "npm"
    exe = shutil.which(pm) or pm

    def script(pkg: Path) -> str | None:
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {}) or {}
        except (OSError, ValueError):
            return None
        return "dev" if "dev" in scripts else "start" if "start" in scripts else None

    root_pkg = repo / "package.json"
    if root_pkg.exists() and script(root_pkg) == "dev":
        return [(repo, [exe, "run", "dev"])]
    out = []
    for pkg in sorted(repo.glob("**/package.json")):
        rel = pkg.relative_to(repo).parts
        if pkg == root_pkg or any(p in _SKIP_DIRS for p in rel):
            continue
        name = script(pkg)
        if name:
            out.append((pkg.parent, [exe, "run", name]))
    return out


_CRED = re.compile(r"([\w.+-]+@[\w-]+(?:\.[\w-]+)+)\s*(?:/|,|:|\bpassword\b:?)\s*`?([^\s`'\")]{6,64})")


def find_login(repo: Path, settings: Settings) -> tuple[str, str] | None:
    """Sign-in for the seeded app: the settings, else an `email / password` pair written in
    the README or a seed file (sample data the project publishes for local use)."""
    if settings.BROWSER_LOGIN_EMAIL and settings.BROWSER_LOGIN_PASSWORD:
        return settings.BROWSER_LOGIN_EMAIL, settings.BROWSER_LOGIN_PASSWORD
    repo = Path(repo)
    files = [p for p in repo.glob("README*") if p.is_file()]
    files += [p for p in repo.glob("**/seed*.*") if p.is_file()
              and not any(x in _SKIP_DIRS for x in p.relative_to(repo).parts)][:10]
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="replace")[:200_000]
        except OSError:
            continue
        m = _CRED.search(text)
        if m:
            return m.group(1), m.group(2)
        # seed code: an object with email and password fields
        em = re.search(r"email\s*:\s*[\"']([^\"']+@[^\"']+)[\"']", text)
        pw = re.search(r"password\s*:\s*[\"']([^\"']{6,64})[\"']", text)
        if em and pw:
            return em.group(1), pw.group(1)
    return None


async def _run_script(repo: Path, cmd: list[str], timeout_s: int) -> tuple[bool, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=str(repo), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, **spawn_kwargs())
    tree = ProcessTree(proc)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
    except asyncio.TimeoutError:
        await tree.kill()
        return False, f"timed out after {timeout_s}s"
    finally:
        tree.close()
    tail = _ANSI.sub("", out.decode("utf-8", "replace")).strip().splitlines()
    return proc.returncode == 0, (tail[-1][:200] if tail else f"exit {proc.returncode}")


async def prepare(repo: Path, settings: Settings) -> list[str]:
    """Make the app runnable the way its README does: `.env` from `.env.example` (only when
    missing), then the root scripts db:up, and db:reset or db:migrate + db:seed."""
    repo = Path(repo)
    notes: list[str] = []
    env, example = repo / ".env", repo / ".env.example"
    if not env.exists() and example.is_file():
        ignored, _ = await _run_script(repo, [shutil.which("git") or "git", "check-ignore",
                                              "-q", ".env"], 30)
        if ignored:             # never create a file the factory's commits could pick up
            shutil.copyfile(example, env)
            notes.append(".env created from .env.example")
        else:
            notes.append(".env not created: the repo does not ignore it")
    try:
        scripts = json.loads((repo / "package.json").read_text(encoding="utf-8")) \
            .get("scripts", {}) or {}
    except (OSError, ValueError):
        return notes
    pm = "pnpm" if (repo / "pnpm-lock.yaml").exists() else \
        "yarn" if (repo / "yarn.lock").exists() else "npm"
    exe = shutil.which(pm) or pm
    steps = [s for s in ("db:up",) if s in scripts]
    steps += ["db:reset"] if "db:reset" in scripts else \
        [s for s in ("db:migrate", "db:seed") if s in scripts]
    for name in steps:
        ok, tail = await _run_script(repo, [exe, "run", name], settings.BROWSER_PREP_TIMEOUT_SEC)
        notes.append(f"{name}: {'ok' if ok else 'failed'} ({tail})")
        if not ok:
            break
    return notes


class DevServers:
    """Start the dev servers, watch their output for local URLs, kill them all at the end."""
    def __init__(self, repo: Path, commands: list[tuple[Path, list[str]]]) -> None:
        self.repo = Path(repo)
        self.commands = commands
        self.trees: list[ProcessTree] = []
        self.urls: list[str] = []
        self.output: list[str] = []
        self._pumps: list[asyncio.Task] = []

    async def start(self) -> None:
        import os
        env = {**os.environ, "BROWSER": "none", "FORCE_COLOR": "0", "NO_COLOR": "1"}
        for cwd, cmd in self.commands:
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=str(cwd), env=env, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                **spawn_kwargs())
            self.trees.append(ProcessTree(proc))
            self._pumps.append(asyncio.create_task(self._pump(proc)))

    async def _pump(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout
        while True:
            line = await proc.stdout.readline()
            if not line:
                return
            text = _ANSI.sub("", line.decode("utf-8", "replace")).rstrip()
            self.output = (self.output + [text])[-200:]
            for m in _URL.finditer(text):
                url = f"http://localhost:{m.group(1)}"
                if url not in self.urls:
                    self.urls.append(url)

    async def web_url(self, timeout_s: float) -> str | None:
        """The first printed URL that serves HTML."""
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout_s
        async with httpx.AsyncClient(timeout=3.0) as client:
            while loop.time() < end:
                for url in list(self.urls):
                    try:
                        r = await client.get(url + "/")
                    except httpx.HTTPError:
                        continue
                    if "text/html" in r.headers.get("content-type", ""):
                        return url
                await asyncio.sleep(1.0)
        return None

    async def stop(self) -> None:
        for t in self.trees:
            try:
                await t.kill()
            finally:
                t.close()
        for p in self._pumps:
            p.cancel()
        await asyncio.gather(*self._pumps, return_exceptions=True)


async def visit(base_url: str, routes: list[str], testids: list[str], screens: Path,
                settings: Settings, login: tuple[str, str] | None = None) -> BrowserReport:
    """Open the app, click through the links on the home page, then the spec's routes."""
    from playwright.async_api import async_playwright

    report = BrowserReport(base_url=base_url)
    screens.mkdir(parents=True, exist_ok=True)
    found: set[str] = set()
    timeout_ms = settings.BROWSER_PAGE_TIMEOUT_SEC * 1000
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(channel=settings.BROWSER_CHANNEL or None,
                                               headless=True)
        except Exception:  # noqa: BLE001 - fall back to Playwright's own Chromium
            browser = await pw.chromium.launch(headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_default_timeout(timeout_ms)
            errors: dict[str, list[str]] = {"console": [], "page": []}
            page.on("console", lambda m: errors["console"].append(m.text[:300])
                    if m.type == "error" else None)
            page.on("pageerror", lambda e: errors["page"].append(str(e)[:300]))

            async def record(path: str, via: str, status: int | None) -> None:
                n = len(report.pages) + 1
                shot = screens / f"{n:02d}-{re.sub(r'[^A-Za-z0-9]+', '_', path).strip('_') or 'home'}.png"
                try:
                    await page.screenshot(path=str(shot), full_page=True)
                except Exception:  # noqa: BLE001
                    shot = None
                for t in testids:
                    if t not in found and await page.locator(f'[data-testid="{t}"]').count():
                        found.add(t)
                report.pages.append(BrowserPage(
                    path=path, via=via, status=status, title=(await page.title())[:200],
                    screenshot=(f"screens/{shot.name}" if shot else ""),
                    console_errors=errors["console"][:10], page_errors=errors["page"][:10],
                    sign_in_wall=await page.locator("input[type=password]").count() > 0))
                errors["console"], errors["page"] = [], []

            async def goto(path: str) -> int | None:
                r = await page.goto(base_url + path, wait_until="domcontentloaded")
                try:
                    await page.wait_for_load_state("networkidle", timeout=timeout_ms)
                except Exception:  # noqa: BLE001 - a busy page is still worth a look
                    pass
                return r.status if r else None

            await record("/", "goto", await goto("/"))
            if report.pages[-1].sign_in_wall:
                report.signed_in = False
                if login:
                    try:
                        await page.locator("input[type=email], input[name*=email i], "
                                           "input[autocomplete=username]").first.fill(login[0])
                        await page.locator("input[type=password]").first.fill(login[1])
                        submit = page.locator("button[type=submit], input[type=submit]")
                        if await submit.count():
                            await submit.first.click()
                        else:
                            await page.locator("input[type=password]").first.press("Enter")
                        await page.wait_for_selector("input[type=password]", state="detached",
                                                     timeout=timeout_ms)
                        try:
                            await page.wait_for_load_state("networkidle", timeout=timeout_ms)
                        except Exception:  # noqa: BLE001
                            pass
                        report.signed_in = True
                        await record("/", "goto", await goto("/"))
                    except Exception as e:  # noqa: BLE001
                        report.pages[-1].page_errors.append(f"sign-in failed: {e}"[:300])
            hrefs = await page.eval_on_selector_all(
                "a[href]", "els => els.map(e => e.getAttribute('href'))")
            links = [h for h in dict.fromkeys(hrefs) if isinstance(h, str)
                     and h.startswith("/") and not h.startswith("//") and h != "/"]
            for href in links[:max(settings.BROWSER_MAX_PAGES - 1, 0)]:
                await goto("/")
                try:
                    await page.click(f'a[href="{href}"]')
                    try:
                        await page.wait_for_load_state("networkidle", timeout=timeout_ms)
                    except Exception:  # noqa: BLE001
                        pass
                    await record(href, "click", None)
                except Exception as e:  # noqa: BLE001
                    report.pages.append(BrowserPage(path=href, via="click",
                                                    page_errors=[f"click failed: {e}"[:300]]))
            for route in routes:                    # the spec's pages, always visited
                if not any(p.path == route for p in report.pages):
                    await record(route, "goto", await goto(route))
        finally:
            await browser.close()
    report.testids_found = [t for t in testids if t in found]
    report.testids_missing = [t for t in testids if t not in found]
    return report


async def browser_check(repo: Path, tokens: list[ContractToken], settings: Settings,
                        emit: Callable[[Event], None] | None = None) -> BrowserReport:
    """Run the whole check; always returns a report and never raises."""
    repo = Path(repo)
    factory = repo / ".factory"
    routes, testids = spec_targets(tokens)
    commands = dev_commands(repo)
    report = BrowserReport(servers=[
        f"{' '.join([Path(cmd[0]).stem, *cmd[1:]])} (in {cwd.relative_to(repo).as_posix()})"
        for cwd, cmd in commands])
    if not settings.BROWSER_CHECK:
        report.skipped_reason = "BROWSER_CHECK is off"
    elif not commands:
        report.skipped_reason = "no dev or start script found"
    else:
        servers = DevServers(repo, commands)
        try:
            if settings.BROWSER_PREPARE:
                report.prep = await prepare(repo, settings)
            await servers.start()
            url = await servers.web_url(settings.BROWSER_START_TIMEOUT_SEC)
            if url is None:
                report.skipped_reason = ("no dev server served HTML within "
                                         f"{settings.BROWSER_START_TIMEOUT_SEC}s; last output: "
                                         + " | ".join(servers.output[-5:])[:400])
            else:
                visited = await visit(url, routes, testids, factory / "screens", settings,
                                      find_login(repo, settings))
                visited.servers, visited.prep = report.servers, report.prep
                report = visited
        except Exception as e:  # noqa: BLE001 - the check is advice, never a failure
            report.error = f"{type(e).__name__}: {e}"[:400]
        finally:
            await servers.stop()
    try:
        factory.mkdir(parents=True, exist_ok=True)
        (factory / "BROWSER_REPORT.json").write_text(report.model_dump_json(indent=2),
                                                     encoding="utf-8")
    except OSError:
        pass
    if emit:
        emit(Event(type="browser_check", data={
            "pages": len(report.pages), "base_url": report.base_url,
            "errors": sum(len(p.console_errors) + len(p.page_errors) for p in report.pages),
            "testids_missing": report.testids_missing, "skipped": report.skipped_reason,
            "error": report.error}))
    return report
