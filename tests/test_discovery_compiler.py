from __future__ import annotations

from pydantic import ValidationError

from capability_runtime.contracts import ActionType, LocatorStrategy
from capability_runtime.discovery import (
    DecisionKind,
    DiscoveryDecision,
    DiscoveryResponseValidationError,
    OpenAIDiscoveryModel,
)


def test_openai_provider_canonicalizes_model_configuration() -> None:
    provider = OpenAIDiscoveryModel(model="  GPT-4o-mini  ", api_key="  test-key  ")

    assert provider.model_name == "gpt-4o-mini"


def test_provider_validation_diagnostic_excludes_rejected_input() -> None:
    try:
        DiscoveryDecision.model_validate(
            {
                "kind": "act",
                "rationale": "safe",
                "action_type": "type",
                "target_ref": "workspace:0",
                "value": "credential-must-not-appear",
                "unexpected": "credential-must-not-appear",
            }
        )
    except ValidationError as exc:
        error = DiscoveryResponseValidationError(exc)
    else:
        raise AssertionError("expected strict decision validation to fail")

    assert "credential-must-not-appear" not in error.safe_summary
    assert "extra_forbidden" in error.safe_summary


def test_decision_semantics_are_checked_outside_response_parsing() -> None:
    inconsistent = DiscoveryDecision(
        kind=DecisionKind.COMPLETE,
        rationale="done",
        action_type=ActionType.CLICK,
        target_ref="workspace:0",
    )

    assert inconsistent.semantic_issue() == (
        "non-action decisions must set action fields to null"
    )


def test_fake_model_exercises_real_discovery_loop(live_project) -> None:
    artifact = live_project.artifact
    assert live_project.discovery_model.call_count == 6
    assert [step.action.type for step in artifact.steps] == [
        ActionType.TYPE,
        ActionType.CLICK,
        ActionType.CLICK,
        ActionType.SELECT,
        ActionType.CLICK,
    ]
    assert artifact.metadata.discovery_provider == "fake"


def test_compiler_parameterizes_concrete_invocation_values(live_project) -> None:
    serialized = live_project.artifact.model_dump_json()
    assert "DEMO-1007" not in serialized
    assert "{{member_id}}" in serialized
    assert "{{delivery_method}}" in serialized
    assert live_project.artifact.metadata.goal_sha256


def test_targets_rank_semantics_before_fallbacks(live_project) -> None:
    search_field = live_project.artifact.steps[0].action.target
    assert search_field is not None
    assert search_field.candidates[0].strategy == LocatorStrategy.ROLE
    assert search_field.candidates[0].stability == "high"
    assert search_field.frame_path[0].value == 'iframe[name="workspace"]'
