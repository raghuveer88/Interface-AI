from __future__ import annotations

import hashlib
from urllib.parse import urlparse

from capability_runtime.contracts import (
    Action,
    ActionType,
    ArtifactMetadata,
    CapabilityArtifact,
    CapabilityPolicy,
    CapabilityStep,
    Compatibility,
    Condition,
    ConditionKind,
    ErrorCategory,
    InputParameter,
    KnownOutcome,
    LocatorCandidate,
    LocatorStrategy,
    OutputField,
    RetryPolicy,
    RiskClass,
    Sensitivity,
    SurfaceType,
    TargetApplication,
    TargetDescriptor,
    ValueType,
)
from capability_runtime.discovery import DiscoveryRun
from capability_runtime.redaction import Redactor


class CapabilityCompiler:
    def compile(self, discovery: DiscoveryRun, *, entrypoint: str) -> CapabilityArtifact:
        parsed = urlparse(entrypoint)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        frame = workspace_frame()
        inputs = _demo_inputs()
        steps: list[CapabilityStep] = []
        for recorded in discovery.actions:
            action = recorded.action.model_copy(deep=True)
            expected_text = recorded.expected_text or _inferred_expected_text(action)
            if action.value is not None:
                action.value = _parameterize(action.value, discovery.inputs)
            preconditions = []
            if action.target is not None:
                preconditions.append(
                    Condition(
                        kind=ConditionKind.TARGET_VISIBLE,
                        expected="visible",
                        target=action.target,
                    )
                )
            postconditions = []
            if action.type in {ActionType.TYPE, ActionType.SELECT} and action.target:
                assert action.value is not None
                postconditions.append(
                    Condition(
                        kind=ConditionKind.TARGET_VALUE_EQUALS,
                        expected=action.value,
                        target=action.target,
                    )
                )
            if expected_text:
                postconditions.append(
                    Condition(
                        kind=ConditionKind.TEXT_VISIBLE,
                        expected=expected_text,
                        target=TargetDescriptor(
                            semantic_name=f"{expected_text} state",
                            candidates=[
                                LocatorCandidate(
                                    strategy=LocatorStrategy.TEXT,
                                    value=expected_text,
                                    exact=False,
                                    stability="high",
                                )
                            ],
                            frame_path=action.target.frame_path if action.target else [],
                        ),
                    )
                )
            steps.append(
                CapabilityStep(
                    id=f"step_{recorded.sequence:02d}",
                    description=_step_description(action),
                    action=action,
                    preconditions=preconditions,
                    postconditions=postconditions,
                    retry=RetryPolicy(
                        max_attempts=2 if action.type == ActionType.CLICK else 1,
                        recoverable_codes=["TRANSIENT_LOAD_TIMEOUT"]
                        if action.type == ActionType.CLICK
                        else [],
                    ),
                    risk=RiskClass.REVERSIBLE,
                )
            )

        artifact = CapabilityArtifact(
            capability_id="ledgerdesk.statement_delivery.review",
            name="Review statement delivery preference",
            description=(
                "Find a member, open the savings account, stage a statement delivery preference, "
                "and stop at the non-committing review checkpoint."
            ),
            target=TargetApplication(
                vendor="LedgerDesk Demo",
                product="Operations Console",
                surface_type=SurfaceType.WEB,
                entrypoint=entrypoint,
            ),
            compatibility=Compatibility(
                vendor_product="ledgerdesk-operations",
                tested_versions=["demo-1.x"],
                tenant_scope="vendor_base",
                observation_fingerprint=discovery.initial_observation.fingerprint,
            ),
            inputs=inputs,
            outputs=_demo_outputs(frame),
            policy=CapabilityPolicy(
                allowed_origins=[origin],
                allowed_route_prefixes=["/"],
                allowed_actions={ActionType.CLICK, ActionType.TYPE, ActionType.SELECT},
                maximum_risk=RiskClass.REVERSIBLE,
                human_confirmation_for={RiskClass.IRREVERSIBLE},
                max_steps=12,
            ),
            steps=steps,
            success_condition=Condition(
                kind=ConditionKind.TEXT_VISIBLE,
                expected="Review statement preference",
                target=TargetDescriptor(
                    semantic_name="review checkpoint heading",
                    candidates=[
                        LocatorCandidate(
                            strategy=LocatorStrategy.ROLE,
                            role="heading",
                            value="Review statement preference",
                            stability="high",
                        )
                    ],
                    frame_path=frame,
                ),
            ),
            known_outcomes=_known_outcomes(frame),
            metadata=ArtifactMetadata(
                discovery_run_id=discovery.run_id,
                discovery_provider=discovery.provider,
                discovery_model=discovery.model,
                discovery_model_calls=discovery.model_calls,
                goal_sha256=hashlib.sha256(discovery.goal.encode()).hexdigest(),
                approved=False,
            ),
        )
        serialized = artifact.model_dump_json()
        if Redactor().text(serialized) != serialized:
            raise ValueError("compiler rejected sensitive data in the capability artifact")
        return artifact


def _parameterize(value: str, inputs: dict[str, object]) -> str:
    matches = [name for name, concrete in inputs.items() if value == str(concrete)]
    if len(matches) == 1:
        return "{{" + matches[0] + "}}"
    return value


def _step_description(action: Action) -> str:
    target = action.target.semantic_name if action.target else "the target surface"
    verbs = {
        ActionType.CLICK: "Activate",
        ActionType.TYPE: "Enter data in",
        ActionType.SELECT: "Choose a value in",
        ActionType.PRESS_KEY: "Send a key to",
        ActionType.NAVIGATE: "Navigate to",
    }
    return f"{verbs[action.type]} {target}"


def _inferred_expected_text(action: Action) -> str | None:
    if action.type != ActionType.CLICK or action.target is None:
        return None
    return {
        "Search member": "Member profile",
        "Open savings account": "Savings account",
        "Continue to review": "Review statement preference",
    }.get(action.target.semantic_name)


def workspace_frame() -> list[LocatorCandidate]:
    return [
        LocatorCandidate(
            strategy=LocatorStrategy.CSS,
            value='iframe[name="workspace"]',
            stability="high",
        )
    ]


def demo_discovery_policy(entrypoint: str) -> CapabilityPolicy:
    parsed = urlparse(entrypoint)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    return CapabilityPolicy(
        allowed_origins=[origin],
        allowed_route_prefixes=["/"],
        allowed_actions={ActionType.CLICK, ActionType.TYPE, ActionType.SELECT},
        maximum_risk=RiskClass.REVERSIBLE,
        human_confirmation_for={RiskClass.IRREVERSIBLE},
        max_steps=12,
    )


def demo_success_condition() -> Condition:
    return Condition(
        kind=ConditionKind.TEXT_VISIBLE,
        expected="Review statement preference",
        target=TargetDescriptor(
            semantic_name="review checkpoint heading",
            candidates=[
                LocatorCandidate(
                    strategy=LocatorStrategy.ROLE,
                    role="heading",
                    value="Review statement preference",
                    stability="high",
                )
            ],
            frame_path=workspace_frame(),
        ),
    )


def _demo_inputs() -> list[InputParameter]:
    return [
        InputParameter(
            name="member_id",
            value_type=ValueType.STRING,
            description="Synthetic training member identifier.",
            pattern=r"^DEMO-[A-Z0-9-]{3,20}$",
            sensitivity=Sensitivity.RESTRICTED,
        ),
        InputParameter(
            name="delivery_method",
            value_type=ValueType.ENUM,
            description="Statement delivery option to stage for review.",
            enum_values=["Paper", "Paperless"],
            sensitivity=Sensitivity.INTERNAL,
        ),
    ]


def _demo_outputs(frame: list[LocatorCandidate]) -> list[OutputField]:
    return [
        _output(
            "member_reference",
            "Masked member reference shown at review.",
            "#review-member",
            frame,
            Sensitivity.RESTRICTED,
        ),
        _output("account_type", "Account type under review.", "#review-account", frame),
        _output(
            "delivery_method", "Requested delivery method at review.", "#review-delivery", frame
        ),
        _output("review_status", "Review checkpoint status.", "#review-status", frame),
    ]


def _output(
    name: str,
    description: str,
    selector: str,
    frame: list[LocatorCandidate],
    sensitivity: Sensitivity = Sensitivity.INTERNAL,
) -> OutputField:
    return OutputField(
        name=name,
        value_type=ValueType.STRING,
        description=description,
        sensitivity=sensitivity,
        target=TargetDescriptor(
            semantic_name=name.replace("_", " "),
            candidates=[
                LocatorCandidate(
                    strategy=LocatorStrategy.CSS,
                    value=selector,
                    stability="high",
                )
            ],
            frame_path=frame,
        ),
    )


def _known_outcomes(frame: list[LocatorCandidate]) -> list[KnownOutcome]:
    state_target = TargetDescriptor(
        semantic_name="workspace state",
        candidates=[
            LocatorCandidate(
                strategy=LocatorStrategy.CSS,
                value="body",
                stability="low",
            )
        ],
        frame_path=frame,
    )
    notice_target = TargetDescriptor(
        semantic_name="system notice",
        candidates=[
            LocatorCandidate(
                strategy=LocatorStrategy.ROLE,
                role="dialog",
                value="Nightly processing completed",
                stability="high",
            )
        ],
    )
    return [
        KnownOutcome(
            code="MEMBER_NOT_FOUND",
            category=ErrorCategory.BUSINESS,
            condition=Condition(
                kind=ConditionKind.TEXT_VISIBLE,
                expected="No member found",
                target=state_target,
                timeout_ms=100,
            ),
            message="No member matched the supplied identifier.",
        ),
        KnownOutcome(
            code="VALIDATION_ERROR",
            category=ErrorCategory.BUSINESS,
            condition=Condition(
                kind=ConditionKind.TEXT_VISIBLE,
                expected="Validation error",
                target=state_target,
                timeout_ms=100,
            ),
            message="The target application rejected the supplied values.",
        ),
        KnownOutcome(
            code="PERMISSION_DENIED",
            category=ErrorCategory.BUSINESS,
            condition=Condition(
                kind=ConditionKind.TEXT_VISIBLE,
                expected="Permission denied",
                target=state_target,
                timeout_ms=100,
            ),
            message="The current operator role cannot access the requested record.",
        ),
        KnownOutcome(
            code="SESSION_EXPIRED",
            category=ErrorCategory.HARD_FAILURE,
            condition=Condition(
                kind=ConditionKind.TEXT_VISIBLE,
                expected="Session expired",
                target=state_target,
                timeout_ms=100,
            ),
            message="The target application session expired and must be re-established.",
        ),
        KnownOutcome(
            code="SYSTEM_NOTICE",
            category=ErrorCategory.RECOVERABLE,
            condition=Condition(
                kind=ConditionKind.TEXT_VISIBLE,
                expected="Nightly processing completed",
                target=notice_target,
                timeout_ms=100,
            ),
            recovery_action=Action(
                type=ActionType.CLICK,
                target=TargetDescriptor(
                    semantic_name="Dismiss system notice",
                    candidates=[
                        LocatorCandidate(
                            strategy=LocatorStrategy.ROLE,
                            role="button",
                            value="Dismiss notice",
                            stability="high",
                        )
                    ],
                ),
            ),
            message="A known informational notice interrupted the workflow.",
        ),
        KnownOutcome(
            code="SUPERVISOR_CONFIRMATION_REQUIRED",
            category=ErrorCategory.RECOVERABLE,
            condition=Condition(
                kind=ConditionKind.TEXT_VISIBLE,
                expected="Supervisor confirmation required",
                target=state_target,
                timeout_ms=100,
            ),
            requires_human=True,
            message="A supervisor must approve this training record in the live session.",
        ),
    ]
