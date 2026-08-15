from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from capability_runtime.contracts import (
    Action,
    CapabilityArtifact,
    Condition,
    ErrorCategory,
    InterventionRequest,
    KnownOutcome,
    Ownership,
    ResultStatus,
    RiskClass,
    RunError,
    RunMetrics,
    RunResult,
    render_template,
)
from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.handoff import HandoffCoordinator
from capability_runtime.policy import PolicyEngine, PolicyViolation
from capability_runtime.surface import SurfaceAdapter, SurfaceError


@dataclass(frozen=True)
class HandledOutcome:
    state: Literal["recovered", "handoff_resumed", "terminal", "escalated"]
    outcome: KnownOutcome
    intervention: InterventionRequest | None = None


class ReplayEngine:
    """Executes only artifact instructions; there is intentionally no model dependency here."""

    def __init__(
        self,
        *,
        artifact: CapabilityArtifact,
        surface: SurfaceAdapter,
        recorder: EvidenceRecorder,
        evidence_dir: Path,
        handoff: HandoffCoordinator | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.artifact = artifact
        self.surface = surface
        self.recorder = recorder
        self.evidence_dir = evidence_dir
        self.handoff = handoff
        self.sleeper = sleeper

    def run(self, supplied_inputs: dict[str, Any]) -> RunResult:
        run_id = f"replay_{uuid4().hex[:12]}"
        started = time.perf_counter()
        steps_attempted = retries = recoveries = handoffs = 0
        try:
            inputs = self.artifact.validate_invocation(supplied_inputs)
        except ValueError as exc:
            return self._result(
                run_id=run_id,
                started=started,
                status=ResultStatus.FAILED,
                steps_attempted=0,
                retries=0,
                recoveries=0,
                handoffs=0,
                error=RunError(
                    category=ErrorCategory.HARD_FAILURE,
                    code="INVOCATION_VALIDATION_ERROR",
                    message=str(exc),
                ),
            )

        policy = PolicyEngine(self.artifact.policy)
        self.recorder.record(
            "replay_started",
            run_id=run_id,
            actor="automation",
            details={
                "capability_id": self.artifact.capability_id,
                "schema_version": self.artifact.schema_version,
                "inputs": inputs,
                "model_calls": 0,
            },
        )
        try:
            self._check_locations(policy)
            initial = self._handle_known_outcomes(
                run_id=run_id,
                step_id="startup",
                policy=policy,
                inputs=inputs,
            )
            if initial:
                if initial.state == "recovered":
                    recoveries += 1
                elif initial.state == "handoff_resumed":
                    recoveries += 1
                    handoffs += 1
                elif initial.state == "escalated":
                    handoffs += 1
                    return self._escalated_result(
                        run_id,
                        started,
                        initial,
                        steps_attempted,
                        retries,
                        recoveries,
                        handoffs,
                    )
                else:
                    return self._outcome_result(
                        run_id,
                        started,
                        initial.outcome,
                        steps_attempted,
                        retries,
                        recoveries,
                        handoffs,
                    )

            for step in self.artifact.steps:
                steps_attempted += 1
                action = _render_action(step.action, inputs)
                self._check_locations(policy)
                if self.handoff:
                    self.handoff.lease.assert_owner(Ownership.AUTOMATION)
                policy.check_action(action, step.risk)
                for precondition in step.preconditions:
                    condition = _render_condition(precondition, inputs)
                    met, observed = self.surface.check(condition)
                    if not met:
                        return self._failure(
                            run_id,
                            started,
                            steps_attempted,
                            retries,
                            recoveries,
                            handoffs,
                            step.id,
                            "PRECONDITION_NOT_MET",
                            str(condition.expected),
                            observed,
                        )

                self.surface.act(action)
                self._check_locations(policy)
                self.recorder.record(
                    "replay_action_completed",
                    run_id=run_id,
                    actor="automation",
                    details={
                        "step_id": step.id,
                        "action": action.type,
                        "target": action.target.semantic_name if action.target else None,
                        "value": action.value,
                        "model_calls": 0,
                    },
                )

                state = self._handle_known_outcomes(
                    run_id=run_id,
                    step_id=step.id,
                    policy=policy,
                    inputs=inputs,
                )
                if state:
                    if state.state == "recovered":
                        recoveries += 1
                    elif state.state == "handoff_resumed":
                        recoveries += 1
                        handoffs += 1
                    elif state.state == "escalated":
                        handoffs += 1
                        return self._escalated_result(
                            run_id,
                            started,
                            state,
                            steps_attempted,
                            retries,
                            recoveries,
                            handoffs,
                        )
                    else:
                        return self._outcome_result(
                            run_id,
                            started,
                            state.outcome,
                            steps_attempted,
                            retries,
                            recoveries,
                            handoffs,
                        )

                for postcondition in step.postconditions:
                    condition = _render_condition(postcondition, inputs)
                    met = False
                    observed = "condition was not evaluated"
                    for check_attempt in range(1, step.retry.max_attempts + 1):
                        met, observed = self.surface.check(condition)
                        if met:
                            break
                        retry_code = "TRANSIENT_LOAD_TIMEOUT"
                        can_retry = retry_code in step.retry.recoverable_codes
                        if check_attempt < step.retry.max_attempts and can_retry:
                            retries += 1
                            self.recorder.record(
                                "postcondition_recheck",
                                run_id=run_id,
                                actor="automation",
                                details={
                                    "step_id": step.id,
                                    "attempt": check_attempt + 1,
                                    "expected": condition.expected,
                                    "recoverable_code": retry_code,
                                    "backoff_ms": step.retry.backoff_ms,
                                },
                            )
                            if step.retry.backoff_ms:
                                self.sleeper(step.retry.backoff_ms / 1_000)
                        else:
                            break
                    if not met:
                        return self._failure(
                            run_id,
                            started,
                            steps_attempted,
                            retries,
                            recoveries,
                            handoffs,
                            step.id,
                            "POSTCONDITION_NOT_MET",
                            str(condition.expected),
                            observed,
                        )

            success = _render_condition(self.artifact.success_condition, inputs)
            met, observed = self.surface.check(success)
            if not met:
                return self._failure(
                    run_id,
                    started,
                    steps_attempted,
                    retries,
                    recoveries,
                    handoffs,
                    self.artifact.steps[-1].id,
                    "SUCCESS_CHECKPOINT_NOT_MET",
                    success.expected,
                    observed,
                )
            outputs = {
                output.name: self.surface.extract_text(output.target)
                for output in self.artifact.outputs
            }
            screenshot = self.surface.capture_screenshot(
                self.evidence_dir / f"{run_id}-success.png"
            )
            self.recorder.record(
                "replay_completed",
                run_id=run_id,
                actor="automation",
                details={
                    "status": ResultStatus.SUCCESS,
                    "outputs": outputs,
                    "checkpoint": success.expected,
                    "screenshot": str(screenshot),
                    "model_calls": 0,
                },
            )
            return self._result(
                run_id=run_id,
                started=started,
                status=ResultStatus.SUCCESS,
                steps_attempted=steps_attempted,
                retries=retries,
                recoveries=recoveries,
                handoffs=handoffs,
                outputs=outputs,
            )
        except PolicyViolation as exc:
            return self._failure(
                run_id,
                started,
                steps_attempted,
                retries,
                recoveries,
                handoffs,
                None,
                exc.code,
                "policy allowlist",
                str(exc),
                category=ErrorCategory.POLICY,
            )
        except SurfaceError as exc:
            return self._failure(
                run_id,
                started,
                steps_attempted,
                retries,
                recoveries,
                handoffs,
                None,
                "SURFACE_ERROR",
                "a uniquely resolvable live control",
                str(exc),
            )

    def _check_locations(self, policy: PolicyEngine) -> None:
        for location in self.surface.locations:
            policy.check_location(location)

    def _handle_known_outcomes(
        self,
        *,
        run_id: str,
        step_id: str,
        policy: PolicyEngine,
        inputs: dict[str, Any],
    ) -> HandledOutcome | None:
        for outcome in self.artifact.known_outcomes:
            condition = _render_condition(outcome.condition, inputs)
            met, _ = self.surface.check(condition)
            if not met:
                continue
            self.recorder.record(
                "known_condition_detected",
                run_id=run_id,
                actor="automation",
                details={
                    "step_id": step_id,
                    "code": outcome.code,
                    "category": outcome.category,
                },
            )
            if outcome.category == ErrorCategory.RECOVERABLE and outcome.recovery_action:
                recovery_action = _render_action(outcome.recovery_action, inputs)
                policy.check_action(recovery_action, risk=RiskClass.REVERSIBLE)
                self.surface.act(recovery_action)
                self._check_locations(policy)
                self.recorder.record(
                    "condition_recovered",
                    run_id=run_id,
                    actor="automation",
                    details={"step_id": step_id, "code": outcome.code},
                )
                return HandledOutcome("recovered", outcome)
            if outcome.category == ErrorCategory.RECOVERABLE and outcome.requires_human:
                if self.handoff is None:
                    return HandledOutcome("escalated", outcome)
                resumed, request = self.handoff.request(
                    run_id=run_id,
                    capability_id=self.artifact.capability_id,
                    step_id=step_id,
                    reason_code=outcome.code,
                    reason=outcome.message,
                    surface=self.surface,
                )
                if not resumed:
                    return HandledOutcome("escalated", outcome, request)
                self._check_locations(policy)
                return HandledOutcome("handoff_resumed", outcome, request)
            return HandledOutcome("terminal", outcome)
        return None

    def _escalated_result(
        self,
        run_id: str,
        started: float,
        handled: HandledOutcome,
        steps_attempted: int,
        retries: int,
        recoveries: int,
        handoffs: int,
    ) -> RunResult:
        self.recorder.record(
            "replay_ended",
            run_id=run_id,
            actor="automation",
            details={
                "status": ResultStatus.ESCALATED,
                "outcome_code": handled.outcome.code,
                "model_calls": 0,
            },
        )
        return self._result(
            run_id=run_id,
            started=started,
            status=ResultStatus.ESCALATED,
            steps_attempted=steps_attempted,
            retries=retries,
            recoveries=recoveries,
            handoffs=handoffs,
            outcome_code=handled.outcome.code,
            intervention=handled.intervention,
        )

    def _outcome_result(
        self,
        run_id: str,
        started: float,
        outcome: KnownOutcome,
        steps_attempted: int,
        retries: int,
        recoveries: int,
        handoffs: int,
    ) -> RunResult:
        if outcome.category == ErrorCategory.BUSINESS:
            status = ResultStatus.BUSINESS_OUTCOME
            error = None
        else:
            status = ResultStatus.FAILED
            error = RunError(
                category=outcome.category,
                code=outcome.code,
                message=outcome.message,
            )
        self.recorder.record(
            "replay_ended",
            run_id=run_id,
            actor="automation",
            details={"status": status, "outcome_code": outcome.code, "model_calls": 0},
        )
        return self._result(
            run_id=run_id,
            started=started,
            status=status,
            steps_attempted=steps_attempted,
            retries=retries,
            recoveries=recoveries,
            handoffs=handoffs,
            outcome_code=outcome.code,
            error=error,
        )

    def _failure(
        self,
        run_id: str,
        started: float,
        steps_attempted: int,
        retries: int,
        recoveries: int,
        handoffs: int,
        step_id: str | None,
        code: str,
        expected: str,
        observed: str,
        *,
        category: ErrorCategory = ErrorCategory.HARD_FAILURE,
    ) -> RunResult:
        screenshot_path = self.evidence_dir / f"{run_id}-failure.png"
        dom_path = self.evidence_dir / f"{run_id}-failure.html"
        try:
            self.surface.capture_screenshot(screenshot_path)
            self.recorder.record_text_snapshot(dom_path, self.surface.capture_dom())
            evidence_path: str | None = str(screenshot_path)
        except Exception:
            # Evidence capture must not replace the original runtime failure if the
            # browser itself has already become unavailable.
            evidence_path = None
        error = RunError(
            category=category,
            code=code,
            message=f"Replay stopped at {step_id or 'startup'}.",
            step_id=step_id,
            expected=expected,
            observed=observed,
            evidence_path=evidence_path,
        )
        self.recorder.record(
            "replay_failed",
            run_id=run_id,
            actor="automation",
            details={
                **error.model_dump(mode="json"),
                "dom_snapshot": str(dom_path),
                "model_calls": 0,
            },
        )
        return self._result(
            run_id=run_id,
            started=started,
            status=ResultStatus.FAILED,
            steps_attempted=steps_attempted,
            retries=retries,
            recoveries=recoveries,
            handoffs=handoffs,
            error=error,
        )

    def _result(
        self,
        *,
        run_id: str,
        started: float,
        status: ResultStatus,
        steps_attempted: int,
        retries: int,
        recoveries: int,
        handoffs: int,
        outputs: dict[str, Any] | None = None,
        outcome_code: str | None = None,
        error: RunError | None = None,
        intervention: InterventionRequest | None = None,
    ) -> RunResult:
        duration_ms = max(0, int((time.perf_counter() - started) * 1000))
        return RunResult(
            run_id=run_id,
            capability_id=self.artifact.capability_id,
            status=status,
            outputs=outputs or {},
            outcome_code=outcome_code,
            error=error,
            intervention=intervention,
            metrics=RunMetrics(
                duration_ms=duration_ms,
                steps_attempted=steps_attempted,
                retries=retries,
                recoveries=recoveries,
                handoffs=handoffs,
                model_calls=0,
            ),
        )


def _render_action(action: Action, inputs: dict[str, Any]) -> Action:
    return action.model_copy(
        update={
            "value": render_template(action.value, inputs),
            "key": render_template(action.key, inputs),
        },
        deep=True,
    )


def _render_condition(condition: Condition, inputs: dict[str, Any]) -> Condition:
    return condition.model_copy(
        update={"expected": render_template(condition.expected, inputs)},
        deep=True,
    )
