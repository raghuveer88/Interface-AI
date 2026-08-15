from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from capability_runtime.compiler import demo_discovery_policy, demo_success_condition
from capability_runtime.contracts import ActionType, LocatorStrategy, Ownership
from capability_runtime.discovery import (
    DecisionKind,
    DiscoveryAgent,
    DiscoveryDecision,
    DiscoveryResponseValidationError,
    DiscoveryStopped,
    FakeDiscoveryModel,
    OpenAIDiscoveryModel,
)
from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.handoff import HandoffCoordinator, ScriptedDemoOperator
from capability_runtime.surface import BrowserSurface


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


def test_discovery_timeout_is_deliberate_and_recorded(live_project, tmp_path) -> None:
    log_path = tmp_path / "timeout.jsonl"
    clock_values = iter([0.0, 2.0])
    model = FakeDiscoveryModel(member_id="DEMO-1007", delivery_method="Paperless")
    with BrowserSurface(headless=True, session_id="timeout-session") as surface:
        surface.start(live_project.base_url + "/")
        agent = DiscoveryAgent(
            model=model,
            surface=surface,
            policy=demo_discovery_policy(live_project.base_url + "/"),
            recorder=EvidenceRecorder(log_path),
            success_condition=demo_success_condition(),
            discovery_timeout_seconds=1.0,
            clock=lambda: next(clock_values),
        )
        with pytest.raises(DiscoveryStopped) as raised:
            agent.run(
                goal="Reach the review checkpoint.",
                inputs={"member_id": "DEMO-1007", "delivery_method": "Paperless"},
            )

    assert raised.value.code == "DISCOVERY_TIMEOUT"
    assert model.call_count == 0
    record = json.loads(log_path.read_text(encoding="utf-8"))
    assert record["event"] == "discovery_timeout"
    assert record["details"]["code"] == "DISCOVERY_TIMEOUT"


def test_discovery_handoff_resumes_the_same_live_session(live_project, tmp_path) -> None:
    target = live_project.base_url + "/"
    log_path = tmp_path / "discovery-handoff.jsonl"
    recorder = EvidenceRecorder(log_path)
    model = FakeDiscoveryModel(member_id="DEMO-ESCALATE", delivery_method="Paperless")
    session_id = "discovery-handoff-session"
    with BrowserSurface(headless=True, session_id=session_id) as surface:
        surface.start(target)
        coordinator = HandoffCoordinator(
            recorder=recorder,
            evidence_dir=tmp_path,
            operator=ScriptedDemoOperator(),
        )
        run = DiscoveryAgent(
            model=model,
            surface=surface,
            policy=demo_discovery_policy(target),
            recorder=recorder,
            success_condition=demo_success_condition(),
            handoff=coordinator,
        ).run(
            goal=(
                "Find member DEMO-ESCALATE, open the savings account, set statement delivery "
                "to Paperless, and stop at review."
            ),
            inputs={"member_id": "DEMO-ESCALATE", "delivery_method": "Paperless"},
        )

    assert "Review statement preference" in run.final_observation.visible_text
    assert coordinator.lease.owner == Ownership.AUTOMATION
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    intervention = next(item for item in records if item["event"] == "intervention_requested")
    human_action = next(item for item in records if item["event"] == "human_action")
    resumed = next(item for item in records if item["event"] == "discovery_handoff_resumed")
    assert intervention["details"]["session_id"] == session_id
    assert human_action["details"]["session_id"] == session_id
    assert resumed["details"]["session_id"] == session_id
    assert "DEMO-ESCALATE" not in intervention["details"]["context"]["goal"]
    assert "[REDACTED_MEMBER_ID]" in intervention["details"]["context"]["goal"]
    assert intervention["details"]["context"]["goal_sha256"]
    assert intervention["details"]["context"]["recent_actions"]
