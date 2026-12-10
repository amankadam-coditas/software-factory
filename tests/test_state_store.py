import asyncio
import os

from backend.models import Event, RunState
from backend.state_store import StateStore


def test_save_load_roundtrip(tmp_path):
    store = StateStore(tmp_path)
    st = RunState(run_id="r1", repo="x", feature="f", stage="PLAN")
    store.save(st)
    loaded = store.load()
    assert loaded == st


def test_crash_between_tmp_write_and_rename_keeps_previous(tmp_path, monkeypatch):
    store = StateStore(tmp_path)
    store.save(RunState(run_id="r1", repo="x", feature="f", stage="SCOUT"))

    def boom(*a, **k):
        raise OSError("simulated crash before rename")

    monkeypatch.setattr(os, "replace", boom)
    try:
        store.save(RunState(run_id="r1", repo="x", feature="f", stage="BUILD"))
    except OSError:
        pass
    monkeypatch.undo()
    assert store.load().stage == "SCOUT"


async def test_two_subscribers_receive_event(tmp_path):
    store = StateStore(tmp_path)
    a, b = store.subscribe(), store.subscribe()
    await store.emit(Event(type="commit", data={"sha": "abc"}))
    ea = await asyncio.wait_for(anext(a), 1)
    eb = await asyncio.wait_for(anext(b), 1)
    assert ea.type == eb.type == "commit"
    assert (tmp_path / "events.jsonl").read_text().count("commit") == 1


async def test_replay_returns_recent(tmp_path):
    store = StateStore(tmp_path)
    await store.event("stage_changed", stage="PLAN")
    store2 = StateStore(tmp_path)  # reloaded from events.jsonl
    sub = store2.subscribe(replay=True)
    ev = await asyncio.wait_for(anext(sub), 1)
    assert ev.data["stage"] == "PLAN"
