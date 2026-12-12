"""New stories from GitHub issues: issues open at run start are the baseline, each new one is
submitted once as a change request, restarts remember what was taken, failures never raise."""
from __future__ import annotations

import asyncio

import pytest

from backend.adapters.change_request import ChangeRequestQueue
from backend.adapters.github_issues import GitHubIssues, issue_text
from tests.conftest import make_settings


def make_issue(n: int, title: str = "", body: str = "") -> dict:
    return {"number": n, "title": title or f"Story {n}", "body": body, "url": f"https://x/{n}"}


class Board:
    def __init__(self, *issues: dict) -> None:
        self.issues = list(issues)
        self.fail = False

    async def __call__(self):
        if self.fail:
            raise RuntimeError("gh: not logged in")
        return list(self.issues)


def make_poller(tmp_path, board, **kw):
    queue = ChangeRequestQueue(tmp_path / ".factory")
    events = []
    s = make_settings(**{"GITHUB_ISSUES": True, **kw})
    return GitHubIssues(tmp_path, queue, s, emit=events.append, lister=board), queue, events


async def test_existing_issues_are_baseline_and_new_ones_become_crs(tmp_path):
    board = Board(make_issue(1, "Old bug"))
    gi, queue, events = make_poller(tmp_path, board)
    assert await gi.check() == []
    board.issues += [make_issue(3, "Top cards", "Show the 5 most reviewed cards."),
                     make_issue(2, "Export CSV")]
    assert await gi.check() == [2, 3]                       # oldest first
    assert await gi.check() == []                           # once only
    crs = queue.all()
    assert [c.channel for c in crs] == ["github", "github"]
    assert crs[1].text == "GitHub issue #3: Top cards\n\nShow the 5 most reviewed cards."
    assert not crs[0].operator_relayed
    assert [e.type for e in events].count("github_issue") == 2


async def test_include_existing_builds_issues_open_at_start(tmp_path):
    gi, queue, _ = make_poller(tmp_path, Board(make_issue(1)),
                               GITHUB_ISSUES_INCLUDE_EXISTING=True)
    assert await gi.check() == [1]


async def test_restart_remembers_baseline_and_taken(tmp_path):
    board = Board(make_issue(1))
    gi, _, _ = make_poller(tmp_path, board)
    await gi.check()
    board.issues.append(make_issue(2))
    await gi.check()
    gi2, queue2, _ = make_poller(tmp_path, board)
    board.issues.append(make_issue(4))
    assert await gi2.check() == [4]


async def test_failure_is_reported_once_and_never_raises(tmp_path, monkeypatch):
    board = Board()
    board.fail = True
    gi, _, events = make_poller(tmp_path, board, GITHUB_ISSUES_POLL_SEC=5)
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) >= 3:
            raise asyncio.CancelledError
    monkeypatch.setattr("backend.adapters.github_issues.asyncio.sleep", fake_sleep)
    with pytest.raises(asyncio.CancelledError):
        await gi.run()
    assert [e.type for e in events] == ["error"]
    assert "not logged in" in events[0].data["message"]


async def test_disabled_does_nothing(tmp_path):
    gi, _, events = make_poller(tmp_path, Board(make_issue(1)), GITHUB_ISSUES=False)
    gi.settings.GITHUB_ISSUES = False
    await gi.run()
    assert events == []


def test_issue_text_without_body():
    assert issue_text(make_issue(7, "Dark mode")) == "GitHub issue #7: Dark mode"
