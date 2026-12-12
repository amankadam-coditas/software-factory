"""Real-browser check: dev servers from the repo's scripts, a click-through of the running app
with screenshots, browser errors and spec test ids recorded, and every server killed."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from backend.core.browser_check import (browser_check, dev_commands, find_login, prepare,
                                        spec_targets)
from backend.core.run_report import trail_files
from backend.models import ContractToken, RunState
from tests.conftest import make_settings

CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")


def tok(token: str, kind: str) -> ContractToken:
    return ContractToken(token=token, kind=kind)


def test_spec_targets_pick_pages_and_test_ids():
    routes, ids = spec_targets([tok("/api/stats", "url_path"), tok("/stats", "url_path"),
                                tok("stats-total-cards", "code"), tok("getStats", "code"),
                                tok("/cards/{id}", "url_path"), tok("stats-row", "string")])
    assert routes == ["/stats"]
    assert ids == ["stats-total-cards", "stats-row"]


def write_pkg(path: Path, scripts: dict) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "package.json").write_text(json.dumps({"name": path.name, "scripts": scripts}),
                                       encoding="utf-8")


def test_dev_commands_prefer_the_root_script_else_each_package(tmp_path):
    write_pkg(tmp_path, {"build": "x"})
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    write_pkg(tmp_path / "apps" / "api", {"dev": "tsx watch src"})
    write_pkg(tmp_path / "apps" / "web", {"dev": "vite"})
    write_pkg(tmp_path / "node_modules" / "dep", {"dev": "no"})
    cmds = dev_commands(tmp_path)
    assert [c.relative_to(tmp_path).as_posix() for c, _ in cmds] == ["apps/api", "apps/web"]
    assert all(Path(cmd[0]).stem.lower() == "pnpm" and cmd[1:] == ["run", "dev"]
               for _, cmd in cmds)
    write_pkg(tmp_path, {"dev": "pnpm -r dev"})
    assert [c for c, _ in dev_commands(tmp_path)] == [tmp_path]


SERVER = r"""
const http = require('http');
const pages = {
  '/': '<html><head><title>Home</title></head><body><a href="/stats">Stats</a></body></html>',
  '/stats': '<html><head><title>Stats</title></head><body>' +
            '<div data-testid="stats-total-cards">3</div>' +
            '<script>console.error("boom from stats")</script></body></html>',
};
const s = http.createServer((req, res) => {
  const body = pages[req.url];
  res.writeHead(body ? 200 : 404, {'Content-Type': 'text/html'});
  res.end(body || 'missing');
});
s.listen(0, '127.0.0.1', () => console.log(`  Local: http://localhost:${s.address().port}/`));
"""


@pytest.mark.skipif(not CHROME.exists() or not shutil.which("node") or not shutil.which("npm"),
                    reason="needs Chrome, node and npm")
async def test_click_through_records_screens_errors_and_test_ids(tmp_path):
    write_pkg(tmp_path, {"dev": "node server.js"})
    (tmp_path / "server.js").write_text(SERVER, encoding="utf-8")
    events = []
    s = make_settings(BROWSER_CHECK=True, BROWSER_START_TIMEOUT_SEC=60)
    report = await browser_check(tmp_path, [tok("/stats", "url_path"),
                                            tok("stats-total-cards", "code"),
                                            tok("stats-top-card", "code")], s, events.append)
    assert report.error is None and report.skipped_reason is None, report
    assert [(p.path, p.via) for p in report.pages] == [("/", "goto"), ("/stats", "click")]
    stats = report.pages[1]
    assert stats.title == "Stats"
    assert any("boom from stats" in e for e in stats.console_errors)
    assert report.testids_found == ["stats-total-cards"]
    assert report.testids_missing == ["stats-top-card"]
    for p in report.pages:
        assert (tmp_path / ".factory" / p.screenshot).stat().st_size > 1000
    assert (tmp_path / ".factory" / "BROWSER_REPORT.json").exists()
    assert events[-1].type == "browser_check" and events[-1].data["errors"] >= 1
    # the screenshots go into the trail unscrubbed, and FACTORY.md says what was checked
    st = RunState(run_id="r", repo=str(tmp_path), feature="f")
    files = trail_files(st, tmp_path / ".factory",
                        make_settings(TRAIL_DIR="factory-logs", TRAIL_DOC="FACTORY.md"))
    shot = f"factory-logs/{report.pages[0].screenshot}"
    assert files[shot] == (tmp_path / ".factory" / report.pages[0].screenshot).read_bytes()
    assert "Real-browser check (headless Chrome): 2 page(s)" in files["FACTORY.md"].decode()


async def test_no_dev_script_is_a_skip_not_an_error(tmp_path):
    write_pkg(tmp_path, {"build": "tsc"})
    report = await browser_check(tmp_path, [], make_settings(BROWSER_CHECK=True))
    assert report.skipped_reason == "no dev or start script found" and report.pages == []


def test_login_comes_from_settings_then_readme_then_seed(tmp_path):
    (tmp_path / "README.md").write_text("pnpm db:seed   # sample data: demo@example.com / password123\n",
                                        encoding="utf-8")
    assert find_login(tmp_path, make_settings()) == ("demo@example.com", "password123")
    assert find_login(tmp_path, make_settings(BROWSER_LOGIN_EMAIL="a@b.co",
                                              BROWSER_LOGIN_PASSWORD="secret12")) == \
        ("a@b.co", "secret12")
    (tmp_path / "README.md").write_text("# app\n", encoding="utf-8")
    seed = tmp_path / "src" / "db" / "seed.ts"
    seed.parent.mkdir(parents=True)
    seed.write_text('export const DEMO = { email: "x@y.dev", name: "X", password: "hunter22" };',
                    encoding="utf-8")
    assert find_login(tmp_path, make_settings()) == ("x@y.dev", "hunter22")


async def test_prepare_copies_env_only_when_ignored_and_runs_db_scripts(tmp_path):
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".env.example").write_text("A=1\n", encoding="utf-8")
    write_pkg(tmp_path, {"db:migrate": "node -e \"require('fs').writeFileSync('m','1')\"",
                         "db:seed": "node -e \"require('fs').writeFileSync('s','1')\""})
    notes = await prepare(tmp_path, make_settings())
    assert not (tmp_path / ".env").exists() and "does not ignore" in notes[0]
    assert [n.split(": ")[0] for n in notes[1:]] == ["db:migrate", "db:seed"]
    assert (tmp_path / "m").exists() and (tmp_path / "s").exists()
    (tmp_path / ".gitignore").write_text(".env\n", encoding="utf-8")
    notes = await prepare(tmp_path, make_settings())
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "A=1\n"
    assert notes[0] == ".env created from .env.example"


SIGNIN = r"""
const http = require('http');
let authed = false;
const login = '<html><head><title>Sign in</title></head><body><form method="post" action="/login">' +
  '<input type="email" name="email"><input type="password" name="password">' +
  '<button type="submit">Sign in</button></form></body></html>';
const home = '<html><head><title>Home</title></head><body><a href="/tasks">Tasks</a></body></html>';
const s = http.createServer((req, res) => {
  if (req.method === 'POST') {
    let b = ''; req.on('data', c => b += c); req.on('end', () => {
      authed = b.includes('demo%40example.com') && b.includes('password123');
      res.writeHead(303, {Location: '/'}); res.end();
    }); return;
  }
  res.writeHead(200, {'Content-Type': 'text/html'});
  res.end(req.url === '/favicon.ico' ? '' : authed ? (req.url === '/tasks' ?
    '<html><head><title>Tasks</title></head><body><ul data-testid="task-list"></ul></body></html>' : home) : login);
});
s.listen(0, '127.0.0.1', () => console.log(`  Local: http://localhost:${s.address().port}/`));
"""


@pytest.mark.skipif(not CHROME.exists() or not shutil.which("node") or not shutil.which("npm"),
                    reason="needs Chrome, node and npm")
async def test_signs_in_with_the_seed_user_and_clicks_through(tmp_path):
    write_pkg(tmp_path, {"dev": "node server.js"})
    (tmp_path / "server.js").write_text(SIGNIN, encoding="utf-8")
    (tmp_path / "README.md").write_text("Sign in as demo@example.com / password123\n",
                                        encoding="utf-8")
    report = await browser_check(tmp_path, [tok("task-list", "code")],
                                 make_settings(BROWSER_CHECK=True, BROWSER_START_TIMEOUT_SEC=60))
    assert report.error is None and report.signed_in is True, report
    assert [p.title for p in report.pages] == ["Sign in", "Home", "Tasks"]
    assert report.testids_found == ["task-list"]
