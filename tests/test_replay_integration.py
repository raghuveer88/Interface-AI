from __future__ import annotations

import json

from capability_runtime.contracts import LocatorCandidate, LocatorStrategy, ResultStatus
from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.handoff import HandoffCoordinator, Ownership, ScriptedDemoOperator
from capability_runtime.replay import ReplayEngine
from capability_runtime.surface import BrowserSurface


def _run(live_project, tmp_path, inputs, *, artifact=None, handoff=None):
    selected = artifact or live_project.artifact
    recorder = EvidenceRecorder(tmp_path / "replay.jsonl")
    with BrowserSurface(headless=True, session_id="integration-replay-session") as surface:
        surface.start(selected.target.entrypoint)
        coordinator = handoff(recorder, surface) if handoff else None
        result = ReplayEngine(
            artifact=selected,
            surface=surface,
            recorder=recorder,
            evidence_dir=tmp_path,
            handoff=coordinator,
        ).run(inputs)
    return result, recorder.log_path, coordinator


def test_replay_succeeds_with_new_inputs_and_zero_model_calls(live_project, tmp_path) -> None:
    calls_before = live_project.discovery_model.call_count
    result, _, _ = _run(
        live_project,
        tmp_path,
        {"member_id": "DEMO-2002", "delivery_method": "Paper"},
    )
    assert result.status == ResultStatus.SUCCESS
    assert result.outputs["delivery_method"] == "Paper"
    assert result.outputs["member_reference"] == "•••• 2002"
    assert result.metrics.model_calls == 0
    assert live_project.discovery_model.call_count == calls_before


def test_not_found_is_a_business_outcome_not_a_crash(live_project, tmp_path) -> None:
    result, _, _ = _run(
        live_project,
        tmp_path,
        {"member_id": "DEMO-4040", "delivery_method": "Paperless"},
    )
    assert result.status == ResultStatus.BUSINESS_OUTCOME
    assert result.outcome_code == "MEMBER_NOT_FOUND"
    assert result.error is None
    assert result.metrics.model_calls == 0


def test_known_notice_is_recovered_without_model(live_project, tmp_path) -> None:
    artifact = live_project.artifact.model_copy(deep=True)
    artifact.target.entrypoint = live_project.base_url + "/?notice=1"
    result, log_path, _ = _run(
        live_project,
        tmp_path,
        {"member_id": "DEMO-2002", "delivery_method": "Paperless"},
        artifact=artifact,
    )
    assert result.status == ResultStatus.SUCCESS
    assert result.metrics.recoveries == 1
    assert '"event":"condition_recovered"' in log_path.read_text(encoding="utf-8")


def test_unresolvable_control_is_a_hard_failure_with_rich_evidence(live_project, tmp_path) -> None:
    artifact = live_project.artifact.model_copy(deep=True)
    assert artifact.steps[0].action.target is not None
    artifact.steps[0].action.target.candidates = [
        LocatorCandidate(
            strategy=LocatorStrategy.ROLE,
            role="textbox",
            value="Control that does not exist",
            stability="high",
        )
    ]
    artifact.steps[0].preconditions[0].target = artifact.steps[0].action.target
    result, _, _ = _run(
        live_project,
        tmp_path,
        {"member_id": "DEMO-2002", "delivery_method": "Paperless"},
        artifact=artifact,
    )
    assert result.status == ResultStatus.FAILED
    assert result.error is not None
    assert result.error.code == "PRECONDITION_NOT_MET"
    assert result.error.evidence_path is not None
    assert (tmp_path / f"{result.run_id}-failure.html").exists()


def test_handoff_transfers_and_resumes_the_same_session(live_project, tmp_path) -> None:
    holder = {}

    def handoff(recorder, surface):
        coordinator = HandoffCoordinator(
            recorder=recorder,
            evidence_dir=tmp_path,
            operator=ScriptedDemoOperator(),
        )
        holder["surface_id"] = surface.session_id
        return coordinator

    result, log_path, coordinator = _run(
        live_project,
        tmp_path,
        {"member_id": "DEMO-ESCALATE", "delivery_method": "Paperless"},
        handoff=handoff,
    )
    assert result.status == ResultStatus.SUCCESS
    assert result.metrics.handoffs == 1
    assert coordinator is not None
    assert coordinator.lease.owner == Ownership.AUTOMATION
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
    intervention = next(item for item in records if item["event"] == "intervention_requested")
    human_action = next(item for item in records if item["event"] == "human_action")
    resumed = next(item for item in records if item["event"] == "automation_resumed")
    assert intervention["details"]["session_id"] == holder["surface_id"]
    assert human_action["details"]["session_id"] == holder["surface_id"]
    assert resumed["details"]["session_id"] == holder["surface_id"]


def test_no_operator_returns_structured_escalation(live_project, tmp_path) -> None:
    def handoff(recorder, surface):
        return HandoffCoordinator(recorder=recorder, evidence_dir=tmp_path, operator=None)

    result, _, coordinator = _run(
        live_project,
        tmp_path,
        {"member_id": "DEMO-ESCALATE", "delivery_method": "Paperless"},
        handoff=handoff,
    )
    assert result.status == ResultStatus.ESCALATED
    assert result.outcome_code == "SUPERVISOR_CONFIRMATION_REQUIRED"
    assert result.intervention is not None
    assert result.intervention.current_location == live_project.base_url + "/"
    assert coordinator is not None
    assert coordinator.lease.owner == Ownership.HUMAN
