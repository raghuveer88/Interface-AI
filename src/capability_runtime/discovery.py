from __future__ import annotations

import hashlib
import json
import os
import time
from collections import Counter
from collections.abc import Callable
from enum import StrEnum
from typing import Any, Protocol
from uuid import uuid4

from pydantic import Field, ValidationError

from capability_runtime.contracts import (
    Action,
    ActionType,
    CapabilityPolicy,
    Condition,
    ConditionKind,
    Ownership,
    RiskClass,
    StrictModel,
)
from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.handoff import HandoffCoordinator
from capability_runtime.policy import PolicyEngine, PolicyViolation
from capability_runtime.surface import Observation, SurfaceAdapter, SurfaceError


class DecisionKind(StrEnum):
    ACT = "act"
    COMPLETE = "complete"
    ESCALATE = "escalate"


class DiscoveryDecision(StrictModel):
    kind: DecisionKind
    rationale: str = Field(min_length=1, max_length=240)
    action_type: ActionType | None = None
    target_ref: str | None = Field(default=None, max_length=100)
    value: str | None = Field(default=None, max_length=500)
    expected_text: str | None = Field(default=None, max_length=240)

    def semantic_issue(self) -> str | None:
        if self.kind == DecisionKind.ACT:
            if self.action_type is None or self.target_ref is None:
                return "act decisions require action_type and target_ref"
            if self.action_type in {ActionType.TYPE, ActionType.SELECT} and self.value is None:
                return f"{self.action_type} requires a value"
        elif any((self.action_type, self.target_ref, self.value)):
            return "non-action decisions must set action fields to null"
        return None


class DiscoveryModel(Protocol):
    provider_name: str
    model_name: str
    call_count: int

    def decide(
        self,
        *,
        goal: str,
        inputs: dict[str, Any],
        observation: Observation,
        recent_actions: list[dict[str, Any]],
        allowed_actions: list[str],
    ) -> DiscoveryDecision: ...


class DiscoveryResponseValidationError(RuntimeError):
    """Carries only validation locations/types, never the rejected model payload."""

    def __init__(self, validation_error: ValidationError) -> None:
        errors = validation_error.errors(
            include_url=False,
            include_context=False,
            include_input=False,
        )
        classifications = []
        for error in errors:
            location = ".".join(str(part) for part in error["loc"]) or "decision"
            classifications.append(f"{location}:{error['type']}")
        self.safe_summary = ",".join(classifications) or "decision:invalid"
        super().__init__("the structured decision failed contract validation")


class OpenAIDiscoveryModel:
    """Small provider boundary; only the discovery path imports or owns an OpenAI client."""

    provider_name = "openai"

    def __init__(self, *, model: str, api_key: str) -> None:
        api_key = api_key.strip()
        model = model.strip().lower()
        if not api_key:
            raise ValueError("OPENAI_API_KEY is required for OpenAI discovery")
        if not model:
            raise ValueError("OPENAI_MODEL is required for OpenAI discovery")
        from openai import OpenAI

        self.model_name = model
        self.call_count = 0
        self._client = OpenAI(api_key=api_key)

    @classmethod
    def from_environment(cls) -> OpenAIDiscoveryModel:
        return cls(
            model=os.environ.get("OPENAI_MODEL", ""),
            api_key=os.environ.get("OPENAI_API_KEY", ""),
        )

    def decide(
        self,
        *,
        goal: str,
        inputs: dict[str, Any],
        observation: Observation,
        recent_actions: list[dict[str, Any]],
        allowed_actions: list[str],
    ) -> DiscoveryDecision:
        payload = {
            "goal": goal,
            "invocation_inputs": inputs,
            "observation": observation.model_dump(mode="json"),
            "recent_actions": recent_actions[-4:],
            "allowed_actions": allowed_actions,
        }
        try:
            response = self._client.responses.parse(
                model=self.model_name,
                input=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": json.dumps(payload, separators=(",", ":"))},
                ],
                text_format=DiscoveryDecision,
            )
        except ValidationError as exc:
            raise DiscoveryResponseValidationError(exc) from exc
        self.call_count += 1
        decision = response.output_parsed
        if decision is None:
            raise RuntimeError("the discovery model returned no parsed decision")
        return decision


class FakeDiscoveryModel:
    """Deterministic, cost-free test double that exercises the real surface loop."""

    provider_name = "fake"
    model_name = "heuristic-test-double"

    def __init__(self, *, member_id: str, delivery_method: str) -> None:
        self.member_id = member_id
        self.delivery_method = delivery_method
        self.call_count = 0

    def decide(
        self,
        *,
        goal: str,
        inputs: dict[str, Any],
        observation: Observation,
        recent_actions: list[dict[str, Any]],
        allowed_actions: list[str],
    ) -> DiscoveryDecision:
        self.call_count += 1
        text = observation.visible_text
        if "Review statement preference" in text:
            return DiscoveryDecision(
                kind=DecisionKind.COMPLETE,
                rationale="The review checkpoint is visible; the requested change has not been committed.",
                expected_text="Review statement preference",
            )
        if "Supervisor confirmation required" in text:
            return DiscoveryDecision(
                kind=DecisionKind.ESCALATE,
                rationale="A supervisor must approve this training record in the live session.",
            )
        if "Savings account" in text:
            delivery = _find_control(observation, role="combobox", name="Statement delivery")
            if delivery.value != self.delivery_method:
                return DiscoveryDecision(
                    kind=DecisionKind.ACT,
                    rationale="Select the requested statement delivery option.",
                    action_type=ActionType.SELECT,
                    target_ref=delivery.ref,
                    value=self.delivery_method,
                )
            button = _find_control(observation, role="button", name="Continue to review")
            return DiscoveryDecision(
                kind=DecisionKind.ACT,
                rationale="Continue to the non-committing review checkpoint.",
                action_type=ActionType.CLICK,
                target_ref=button.ref,
                expected_text="Review statement preference",
            )
        if "Member profile" in text:
            link = _find_control(observation, role="link", name="Open savings account")
            return DiscoveryDecision(
                kind=DecisionKind.ACT,
                rationale="Open the member's savings account.",
                action_type=ActionType.CLICK,
                target_ref=link.ref,
                expected_text="Savings account",
            )
        if "Find a member" in text:
            field = _find_control(observation, role="textbox", name="Member ID")
            if field.value != self.member_id:
                return DiscoveryDecision(
                    kind=DecisionKind.ACT,
                    rationale="Enter the supplied member identifier in the search field.",
                    action_type=ActionType.TYPE,
                    target_ref=field.ref,
                    value=self.member_id,
                )
            button = _find_control(observation, role="button", name="Search member")
            return DiscoveryDecision(
                kind=DecisionKind.ACT,
                rationale="Submit the member lookup.",
                action_type=ActionType.CLICK,
                target_ref=button.ref,
                expected_text="Member profile",
            )
        return DiscoveryDecision(
            kind=DecisionKind.ESCALATE,
            rationale="The current state does not match a safe known step.",
        )


class RecordedDiscoveryAction(StrictModel):
    sequence: int
    action: Action
    rationale: str
    expected_text: str | None = None
    before_fingerprint: str
    after_fingerprint: str


class DiscoveryRun(StrictModel):
    run_id: str
    goal: str
    inputs: dict[str, Any]
    provider: str
    model: str
    model_calls: int
    actions: list[RecordedDiscoveryAction]
    initial_observation: Observation
    final_observation: Observation


class DiscoveryStopped(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class DiscoveryAgent:
    def __init__(
        self,
        *,
        model: DiscoveryModel,
        surface: SurfaceAdapter,
        policy: CapabilityPolicy,
        recorder: EvidenceRecorder,
        success_condition: Condition,
        max_steps: int = 12,
        discovery_timeout_seconds: float = 120.0,
        handoff: HandoffCoordinator | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if discovery_timeout_seconds <= 0:
            raise ValueError("discovery_timeout_seconds must be greater than zero")
        self.model = model
        self.surface = surface
        self.policy = policy
        self.policy_engine = PolicyEngine(policy)
        self.recorder = recorder
        self.success_condition = success_condition
        self.max_steps = min(max_steps, policy.max_steps)
        self.discovery_timeout_seconds = discovery_timeout_seconds
        self.handoff = handoff
        self.clock = clock
        self.run_id: str | None = None

    def run(self, *, goal: str, inputs: dict[str, Any]) -> DiscoveryRun:
        run_id = f"disc_{uuid4().hex[:12]}"
        self.run_id = run_id
        started = self.clock()
        deadline = started + self.discovery_timeout_seconds
        initial = self.surface.observe()
        self._check_deadline(run_id=run_id, started=started, deadline=deadline)
        current = initial
        actions: list[RecordedDiscoveryAction] = []
        action_counts: Counter[str] = Counter()
        progress_counts: Counter[str] = Counter()
        decision_feedback: list[dict[str, Any]] = []
        rejected_completions = 0
        rejected_decisions = 0
        self.recorder.record(
            "discovery_started",
            run_id=run_id,
            actor="automation",
            details={
                "provider": self.model.provider_name,
                "model": self.model.model_name,
                "llm_backed": self.model.provider_name == "openai",
                "goal_sha256": hashlib.sha256(goal.encode()).hexdigest(),
                "location": current.location,
            },
        )

        for sequence in range(1, self.max_steps + 1):
            self._check_deadline(run_id=run_id, started=started, deadline=deadline)
            self._check_locations()
            if self.handoff:
                self.handoff.lease.assert_owner(Ownership.AUTOMATION)
            try:
                decision = self.model.decide(
                    goal=goal,
                    inputs=inputs,
                    observation=current,
                    recent_actions=(
                        [
                            {
                                "type": item.action.type,
                                "target": item.action.target.semantic_name
                                if item.action.target
                                else None,
                                "rationale": item.rationale,
                            }
                            for item in actions
                        ]
                        + decision_feedback
                    )[-4:],
                    allowed_actions=sorted(item.value for item in self.policy.allowed_actions),
                )
            except Exception as exc:
                classification = type(exc).__name__
                if isinstance(exc, DiscoveryResponseValidationError):
                    classification = f"{classification}({exc.safe_summary})"
                raise DiscoveryStopped(
                    "MODEL_PROVIDER_ERROR",
                    f"the discovery provider failed with {classification}",
                ) from exc
            self.recorder.record(
                "model_decision",
                run_id=run_id,
                actor="model",
                details={
                    "sequence": sequence,
                    "kind": decision.kind,
                    "action_type": decision.action_type,
                    "target_ref": decision.target_ref,
                    "rationale": decision.rationale,
                    "expected_text": decision.expected_text,
                },
            )
            self._check_deadline(run_id=run_id, started=started, deadline=deadline)
            semantic_issue = decision.semantic_issue()
            if semantic_issue:
                rejected_decisions += 1
                self.recorder.record(
                    "model_decision_rejected",
                    run_id=run_id,
                    actor="automation",
                    details={
                        "sequence": sequence,
                        "reason": semantic_issue,
                    },
                )
                decision_feedback.append(
                    {
                        "type": "decision_rejected",
                        "reason": semantic_issue,
                    }
                )
                if rejected_decisions >= 3:
                    current = self._request_handoff(
                        run_id=run_id,
                        sequence=sequence,
                        goal=goal,
                        actions=actions,
                        current=current,
                        reason_code="INVALID_MODEL_DECISION",
                        reason="The model returned three rejected decisions.",
                        started=started,
                        deadline=deadline,
                    )
                    rejected_decisions = 0
                    decision_feedback.clear()
                continue
            if decision.kind == DecisionKind.COMPLETE:
                met, _observed = self.surface.check(self.success_condition)
                if not met:
                    rejected_completions += 1
                    self.recorder.record(
                        "model_completion_rejected",
                        run_id=run_id,
                        actor="automation",
                        details={
                            "sequence": sequence,
                            "required_checkpoint": self.success_condition.expected,
                            "reason": "required checkpoint is not visible",
                        },
                    )
                    decision_feedback.append(
                        {
                            "type": "completion_rejected",
                            "reason": "required review checkpoint is not visible",
                            "required_checkpoint": self.success_condition.expected,
                        }
                    )
                    if rejected_completions >= 2:
                        current = self._request_handoff(
                            run_id=run_id,
                            sequence=sequence,
                            goal=goal,
                            actions=actions,
                            current=current,
                            reason_code="UNVERIFIED_COMPLETION",
                            reason=(
                                "The model declared completion twice before the required checkpoint."
                            ),
                            started=started,
                            deadline=deadline,
                        )
                        rejected_completions = 0
                        decision_feedback.clear()
                    continue
                self.recorder.record(
                    "discovery_completed",
                    run_id=run_id,
                    actor="automation",
                    details={
                        "steps": len(actions),
                        "model_calls": self.model.call_count,
                        "checkpoint": self.success_condition.expected,
                    },
                )
                return DiscoveryRun(
                    run_id=run_id,
                    goal=goal,
                    inputs=inputs,
                    provider=self.model.provider_name,
                    model=self.model.model_name,
                    model_calls=self.model.call_count,
                    actions=actions,
                    initial_observation=initial,
                    final_observation=current,
                )
            if decision.kind == DecisionKind.ESCALATE:
                current = self._request_handoff(
                    run_id=run_id,
                    sequence=sequence,
                    goal=goal,
                    actions=actions,
                    current=current,
                    reason_code="MODEL_ESCALATED",
                    reason=decision.rationale,
                    started=started,
                    deadline=deadline,
                )
                action_counts.clear()
                progress_counts.clear()
                decision_feedback.clear()
                continue

            assert decision.action_type is not None and decision.target_ref is not None
            target = self.surface.target_from_ref(decision.target_ref)
            value_actions = {ActionType.TYPE, ActionType.SELECT, ActionType.NAVIGATE}
            action = Action(
                type=decision.action_type,
                target=target,
                value=decision.value if decision.action_type in value_actions else None,
            )
            try:
                self.policy_engine.check_action(action, risk=_risk_for(action.type))
            except PolicyViolation as exc:
                raise DiscoveryStopped(exc.code, str(exc)) from exc
            try:
                _validate_action_value(action, inputs)
            except DiscoveryStopped as exc:
                rejected_decisions += 1
                self.recorder.record(
                    "model_decision_rejected",
                    run_id=run_id,
                    actor="automation",
                    details={
                        "sequence": sequence,
                        "reason": exc.code,
                    },
                )
                decision_feedback.append(
                    {
                        "type": "decision_rejected",
                        "reason": (
                            "action value must exactly match a value in invocation_inputs"
                        ),
                    }
                )
                if rejected_decisions >= 3:
                    current = self._request_handoff(
                        run_id=run_id,
                        sequence=sequence,
                        goal=goal,
                        actions=actions,
                        current=current,
                        reason_code="INVALID_MODEL_DECISION",
                        reason="The model returned three rejected decisions.",
                        started=started,
                        deadline=deadline,
                    )
                    rejected_decisions = 0
                    decision_feedback.clear()
                continue
            action_key = json.dumps(action.model_dump(mode="json"), sort_keys=True)
            action_counts[action_key] += 1
            if action_counts[action_key] > 2:
                current = self._request_handoff(
                    run_id=run_id,
                    sequence=sequence,
                    goal=goal,
                    actions=actions,
                    current=current,
                    reason_code="REPEATED_ACTION",
                    reason="The same action was selected three times.",
                    started=started,
                    deadline=deadline,
                )
                action_counts.clear()
                progress_counts.clear()
                decision_feedback.clear()
                continue

            before = current
            try:
                self.surface.act(action)
            except SurfaceError as exc:
                raise DiscoveryStopped("SURFACE_ACTION_FAILED", str(exc)) from exc
            self._check_locations()
            verified_expected_text: str | None = None
            if decision.expected_text:
                expected = Condition(
                    kind=ConditionKind.TEXT_VISIBLE,
                    expected=decision.expected_text,
                    target=target,
                )
                expected_met, _expected_observed = self.surface.check(expected)
                if expected_met:
                    verified_expected_text = decision.expected_text
                else:
                    self.recorder.record(
                        "model_expectation_rejected",
                        run_id=run_id,
                        actor="automation",
                        details={
                            "sequence": sequence,
                            "reason": "expected text was not visible after the action",
                        },
                    )
            current = self.surface.observe()
            progress_key = _progress_key(current)
            progress_counts[progress_key] += 1
            actions.append(
                RecordedDiscoveryAction(
                    sequence=len(actions) + 1,
                    action=action,
                    rationale=decision.rationale,
                    expected_text=verified_expected_text,
                    before_fingerprint=before.fingerprint,
                    after_fingerprint=current.fingerprint,
                )
            )
            rejected_decisions = 0
            decision_feedback.clear()
            self.recorder.record(
                "surface_action_completed",
                run_id=run_id,
                actor="automation",
                details={
                    "sequence": sequence,
                    "action": action.type,
                    "target": target.semantic_name,
                    "value": action.value,
                    "location": current.location,
                    "observation_fingerprint": current.fingerprint,
                },
            )
            self._check_deadline(run_id=run_id, started=started, deadline=deadline)
            if progress_counts[progress_key] > 2:
                current = self._request_handoff(
                    run_id=run_id,
                    sequence=sequence,
                    goal=goal,
                    actions=actions,
                    current=current,
                    reason_code="NO_PROGRESS",
                    reason="The observed UI stopped changing.",
                    started=started,
                    deadline=deadline,
                )
                action_counts.clear()
                progress_counts.clear()
                decision_feedback.clear()

        raise DiscoveryStopped("MAX_STEPS", f"discovery exceeded {self.max_steps} steps")

    def _check_locations(self) -> None:
        try:
            for location in self.surface.locations:
                self.policy_engine.check_location(location)
        except PolicyViolation as exc:
            raise DiscoveryStopped(exc.code, str(exc)) from exc

    def _check_deadline(self, *, run_id: str, started: float, deadline: float) -> None:
        now = self.clock()
        if now < deadline:
            return
        self.recorder.record(
            "discovery_timeout",
            run_id=run_id,
            actor="automation",
            details={
                "code": "DISCOVERY_TIMEOUT",
                "timeout_seconds": self.discovery_timeout_seconds,
                "elapsed_seconds": max(0.0, now - started),
                "model_calls": self.model.call_count,
            },
        )
        raise DiscoveryStopped(
            "DISCOVERY_TIMEOUT",
            f"discovery exceeded {self.discovery_timeout_seconds:g} seconds",
        )

    def _request_handoff(
        self,
        *,
        run_id: str,
        sequence: int,
        goal: str,
        actions: list[RecordedDiscoveryAction],
        current: Observation,
        reason_code: str,
        reason: str,
        started: float,
        deadline: float,
    ) -> Observation:
        if self.handoff is None:
            raise DiscoveryStopped(reason_code, reason)
        self._check_deadline(run_id=run_id, started=started, deadline=deadline)
        recent_actions = [
            {
                "type": item.action.type,
                "target": item.action.target.semantic_name if item.action.target else None,
            }
            for item in actions[-4:]
        ]
        resumed, request = self.handoff.request(
            run_id=run_id,
            capability_id=f"discovery.{hashlib.sha256(goal.encode()).hexdigest()[:12]}",
            step_id=f"discovery_{sequence:02d}",
            reason_code=reason_code,
            reason=reason,
            surface=self.surface,
            context={
                "goal": goal,
                "goal_sha256": hashlib.sha256(goal.encode()).hexdigest(),
                "discovery_sequence": sequence,
                "observation_fingerprint": current.fingerprint,
                "frame_locations": current.frame_locations,
                "recent_actions": recent_actions,
            },
        )
        if not resumed:
            raise DiscoveryStopped(
                "HUMAN_INTERVENTION_REQUIRED",
                f"human intervention is pending for {request.reason_code}",
            )
        self._check_deadline(run_id=run_id, started=started, deadline=deadline)
        self._check_locations()
        observation = self.surface.observe()
        self.recorder.record(
            "discovery_handoff_resumed",
            run_id=run_id,
            actor="automation",
            details={
                "intervention_id": request.intervention_id,
                "session_id": self.surface.session_id,
                "observation_fingerprint": observation.fingerprint,
            },
        )
        return observation


def _find_control(observation: Observation, *, role: str, name: str) -> Any:
    matches = [
        control
        for control in observation.controls
        if control.role == role and control.name.lower() == name.lower()
    ]
    if len(matches) != 1:
        raise DiscoveryStopped(
            "FAKE_MODEL_TARGET_ERROR",
            f"expected one {role} named {name!r}, found {len(matches)}",
        )
    return matches[0]


def _validate_action_value(
    action: Action,
    inputs: dict[str, Any],
) -> None:
    if action.value is None:
        return
    permitted = {str(value).strip() for value in inputs.values()}
    if action.type == ActionType.SELECT:
        permitted.update({"Paper", "Paperless"})
    normalized = action.value.strip()
    canonical_values = {value.casefold(): value for value in permitted}
    canonical = canonical_values.get(normalized.casefold())
    if canonical is None:
        raise DiscoveryStopped(
            "UNTRUSTED_ACTION_VALUE",
            "the model attempted to enter a value outside the invocation contract",
        )
    action.value = canonical


def _risk_for(action_type: ActionType) -> RiskClass:
    if action_type == ActionType.NAVIGATE:
        return RiskClass.READ_ONLY
    return RiskClass.REVERSIBLE


def _progress_key(observation: Observation) -> str:
    data = {
        "text": observation.visible_text,
        "controls": [(item.ref, item.value, item.disabled) for item in observation.controls],
        "frames": observation.frame_locations,
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


_SYSTEM_PROMPT = """You are a computer-use discovery controller for a synthetic banking training app.
Choose exactly one safe next action from the latest structured observation, or declare completion/escalation.
Use only a control ref present in the observation and only an allowed action. Never invent selectors or URLs.
Type only values explicitly present in the goal. Stop at a review screen; never submit or commit a change.
For type/select actions, copy the value exactly from invocation_inputs.
Use expected_text for clicks that should transition to a new visible state. Declare completion only when the
visible_text contains the exact phrase "Review statement preference". Selecting a delivery value is not
completion; continue to the review screen. If a control already has the requested value, do not select it again.
An independent checkpoint still verifies completion. Return a
concise operational rationale, not private chain-of-thought. For act decisions, provide action_type and
target_ref, plus value for type/select. For complete/escalate decisions, set action_type, target_ref, and value
to null."""
