"""Real-browser check: dev servers from the repo's scripts, a click-through of the running app
with screenshots, browser errors and spec test ids recorded, and every server killed."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from backend.core.browser_check import browser_check, dev_commands, spec_targets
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
