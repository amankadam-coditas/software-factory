"""Escalations: the only way the factory asks a human anything.

Only four conditions may raise one (install and baseline both failed, planner output invalid
after repair, push failed after retries, a missing secret). In dark-factory mode, or when
nobody answers within ESCALATION_TIMEOUT_SEC, the proposed default is applied and recorded in
ASSUMPTIONS.md as [AUTO-RESOLVED]; a human answer counts as an intervention."""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from ..config import Settings
from ..models import Escalation, Event, RunState, Stage, utcnow
from ..state_store import StateStore


class EscalationResult(BaseModel):
    id: str
    response: str
    auto_resolved: bool


class EscalationManager:
    def __init__(self, settings: Settings, store: StateStore, factory_dir: Path, *,
                 get_state: Callable[[], RunState | None] | None = None,
                 set_stage: Callable[[Stage], None] | None = None,
                 checkpoint: Callable[[], None] | None = None) -> None:
        self.settings = settings
        self.store = store
        self.factory_dir = Path(factory_dir)
        self._get_state = get_state or (lambda: None)
        self._set_stage = set_stage
        self._checkpoint = checkpoint
        self._open: dict[str, Escalation] = {}
        self._waiters: dict[str, asyncio.Future[str]] = {}
        self.history: list[Escalation] = []

    def attach(self, orchestrator: Any) -> None:
        """Bind to the orchestrator that owns the run state."""
        self._get_state = lambda: orchestrator.state
        self._set_stage = orchestrator.set_stage
        self._checkpoint = orchestrator.checkpoint

    # ---- plumbing ------------------------------------------------------------------
    def _emit(self, type_: str, **data: Any) -> None:
        self.store.emit_nowait(Event(type=type_, data=data))

    def _note(self, line: str) -> None:
        self.factory_dir.mkdir(parents=True, exist_ok=True)
        with open(self.factory_dir / "ASSUMPTIONS.md", "a", encoding="utf-8") as fh:
            fh.write(f"\n- {line}\n")

    def pending(self) -> list[Escalation]:
        return list(self._open.values())

    # ---- raise / answer --------------------------------------------------------------
    async def raise_(self, question: str, proposed_default: str,
                     context: dict[str, Any] | None = None) -> EscalationResult:
        st = self._get_state()
        esc = Escalation(id=f"esc-{uuid.uuid4().hex[:6]}", question=question,
                         proposed_default=proposed_default, context=context or {})
        dark = self.settings.DARK_FACTORY_MODE or (st is not None and st.dark_mode)
        if dark:
            return self._auto(esc, "dark factory mode")
        previous = st.stage if st is not None else None
        self._open[esc.id] = esc
        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._waiters[esc.id] = fut
        if self._set_stage is not None:
            self._set_stage(Stage.WAITING_FOR_HUMAN)
        timeout = self.settings.ESCALATION_TIMEOUT_SEC
        self._emit("escalation_requested", id=esc.id, question=question,
                   proposed_default=proposed_default, context=esc.context,
                   timeout_s=timeout)
        try:
            response = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            result = self._auto(esc, f"no answer within {timeout}s")
        else:
            esc.response = response
            self.history.append(esc)
            if st is not None:
                st.human_interventions += 1
                st.human_inputs.append({"at": utcnow().isoformat(), "kind": "escalation_answer",
                                        "summary": f"{question[:160]} -> {response[:160]}"})
            self._note(f"[HUMAN] {question} -> {response}")
            self._emit("human_input", kind="escalation_answer", id=esc.id, response=response)
            result = EscalationResult(id=esc.id, response=response, auto_resolved=False)
        finally:
            self._open.pop(esc.id, None)
            self._waiters.pop(esc.id, None)
        if previous is not None and self._set_stage is not None:
            self._set_stage(Stage(previous))
        elif self._checkpoint is not None:
            self._checkpoint()
        return result

    def _auto(self, esc: Escalation, why: str) -> EscalationResult:
        esc.response, esc.auto_resolved = esc.proposed_default, True
        self.history.append(esc)
        st = self._get_state()
        if st is not None:
            st.auto_resolved_escalations += 1
        self._note(f"[AUTO-RESOLVED] {esc.question} -> {esc.proposed_default} ({why})")
        self._emit("escalation_resolved", id=esc.id, auto_resolved=True,
                   response=esc.proposed_default, reason=why)
        if self._checkpoint is not None and st is not None:
            self._checkpoint()
        return EscalationResult(id=esc.id, response=esc.proposed_default, auto_resolved=True)

    def answer(self, escalation_id: str, response: str) -> None:
        fut = self._waiters.get(escalation_id)
        if fut is None or fut.done():
            raise KeyError(f"no open escalation {escalation_id}")
        fut.set_result(response)
