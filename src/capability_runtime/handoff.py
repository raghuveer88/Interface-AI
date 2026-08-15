from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from capability_runtime.contracts import (
    Action,
    ActionType,
    InterventionRequest,
    LocatorCandidate,
    LocatorStrategy,
    Ownership,
    TargetDescriptor,
)
from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.surface import SurfaceAdapter


class OwnershipError(RuntimeError):
    pass


@dataclass
class ControlLease:
    owner: Ownership = Ownership.AUTOMATION
    generation: int = 0

    def __post_init__(self) -> None:
        self._lock = threading.RLock()

    def transfer(self, *, expected: Ownership, new_owner: Ownership) -> int:
        with self._lock:
            if self.owner != expected:
                raise OwnershipError(
                    f"control transfer expected {expected}, but current owner is {self.owner}"
                )
            self.owner = new_owner
            self.generation += 1
            return self.generation

    def assert_owner(self, expected: Ownership) -> None:
        with self._lock:
            if self.owner != expected:
                raise OwnershipError(f"{expected} does not own the live session")


class HumanOperator(Protocol):
    name: str

    def operate(
        self,
        *,
        surface: SurfaceAdapter,
        request: InterventionRequest,
        recorder: EvidenceRecorder,
    ) -> bool: ...


class HandoffCoordinator:
    def __init__(
        self,
        *,
        recorder: EvidenceRecorder,
        evidence_dir: Path,
        operator: HumanOperator | None,
    ) -> None:
        self.recorder = recorder
        self.evidence_dir = evidence_dir
        self.operator = operator
        self.lease = ControlLease()

    def request(
        self,
        *,
        run_id: str,
        capability_id: str,
        step_id: str,
        reason_code: str,
        reason: str,
        surface: SurfaceAdapter,
        context: dict[str, Any] | None = None,
    ) -> tuple[bool, InterventionRequest]:
        self.lease.assert_owner(Ownership.AUTOMATION)
        screenshot = surface.capture_screenshot(self.evidence_dir / f"{run_id}-intervention.png")
        request = InterventionRequest(
            intervention_id=f"int_{uuid4().hex[:12]}",
            run_id=run_id,
            capability_id=capability_id,
            step_id=step_id,
            reason_code=reason_code,
            reason=reason,
            ownership=Ownership.HUMAN,
            screenshot_path=str(screenshot),
            current_location=surface.location,
            context=context or {},
        )
        generation = self.lease.transfer(expected=Ownership.AUTOMATION, new_owner=Ownership.HUMAN)
        self.recorder.record(
            "intervention_requested",
            run_id=run_id,
            actor="automation",
            details={
                **request.model_dump(mode="json"),
                "session_id": surface.session_id,
                "lease_generation": generation,
            },
        )
        if self.operator is None:
            return False, request

        completed = self.operator.operate(
            surface=surface,
            request=request,
            recorder=self.recorder,
        )
        if not completed:
            return False, request
        generation = self.lease.transfer(expected=Ownership.HUMAN, new_owner=Ownership.AUTOMATION)
        self.recorder.record(
            "automation_resumed",
            run_id=run_id,
            actor="automation",
            details={
                "intervention_id": request.intervention_id,
                "session_id": surface.session_id,
                "lease_generation": generation,
            },
        )
        return True, request


class ScriptedDemoOperator:
    """Minimal operator adapter used for repeatable evidence; the control lease is still real."""

    name = "scripted-demo-operator"

    def operate(
        self,
        *,
        surface: SurfaceAdapter,
        request: InterventionRequest,
        recorder: EvidenceRecorder,
    ) -> bool:
        action = Action(
            type=ActionType.CLICK,
            target=TargetDescriptor(
                semantic_name="Approve once and continue",
                candidates=[
                    LocatorCandidate(
                        strategy=LocatorStrategy.ROLE,
                        role="button",
                        value="Approve once and continue",
                        stability="high",
                    )
                ],
                frame_path=[
                    LocatorCandidate(
                        strategy=LocatorStrategy.CSS,
                        value='iframe[name="workspace"]',
                        stability="high",
                    )
                ],
            ),
        )
        surface.act(action)
        recorder.record(
            "human_action",
            run_id=request.run_id,
            actor="human",
            details={
                "operator": self.name,
                "action": action.type,
                "target": action.target.semantic_name if action.target else None,
                "session_id": surface.session_id,
                "intervention_id": request.intervention_id,
            },
        )
        return True


class InteractiveBrowserOperator:
    name = "interactive-browser-operator"

    def operate(
        self,
        *,
        surface: SurfaceAdapter,
        request: InterventionRequest,
        recorder: EvidenceRecorder,
    ) -> bool:
        print(
            "Automation is paused. Complete the requested action in the open browser, "
            "then press Enter here to return control."
        )
        input()
        recorder.record(
            "human_action",
            run_id=request.run_id,
            actor="human",
            details={
                "operator": self.name,
                "action": "manual browser interaction",
                "session_id": surface.session_id,
                "intervention_id": request.intervention_id,
            },
        )
        return True
