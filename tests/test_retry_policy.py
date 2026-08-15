from __future__ import annotations

from pathlib import Path

from capability_runtime.contracts import Action, Condition, ResultStatus, TargetDescriptor
from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.replay import ReplayEngine
from capability_runtime.surface import Observation


class RetrySurface:
    session_id = "retry-policy-session"

    def __init__(self, *, location: str, transient_failures: int) -> None:
        self.location = location
        self.locations = [location]
        self.transient_failures = transient_failures
        self.postcondition_checks = 0
        self.actions = 0

    def start(self, entrypoint: str) -> None:
        return

    def observe(self) -> Observation:
        raise AssertionError("observation is not used by deterministic replay")

    def target_from_ref(self, ref: str) -> TargetDescriptor:
        raise AssertionError("observation references are not used by deterministic replay")

    def check(self, condition: Condition) -> tuple[bool, str]:
        terminal_states = {
            "No member found",
            "Validation error",
            "Permission denied",
            "Session expired",
            "Nightly processing completed",
            "Supervisor confirmation required",
        }
        if condition.expected in terminal_states:
            return False, "no exceptional state"
        if condition.expected == "Member profile":
            self.postcondition_checks += 1
            if self.postcondition_checks <= self.transient_failures:
                return False, "transition still pending"
        return True, str(condition.expected)

    def act(self, action: Action) -> None:
        self.actions += 1

    def extract_text(self, target: TargetDescriptor) -> str:
        return "unused"

    def capture_screenshot(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return path

    def capture_dom(self) -> str:
        return "<html><body>retry test</body></html>"


def _single_click_artifact(live_project):
    artifact = live_project.artifact.model_copy(deep=True)
    artifact.steps = [artifact.steps[1]]
    artifact.outputs = []
    return artifact


def test_retry_policy_honors_attempts_classification_and_backoff(live_project, tmp_path) -> None:
    artifact = _single_click_artifact(live_project)
    artifact.steps[0].retry.max_attempts = 2
    artifact.steps[0].retry.backoff_ms = 125
    artifact.steps[0].retry.recoverable_codes = ["TRANSIENT_LOAD_TIMEOUT"]
    surface = RetrySurface(location=artifact.target.entrypoint, transient_failures=1)
    delays: list[float] = []

    result = ReplayEngine(
        artifact=artifact,
        surface=surface,
        recorder=EvidenceRecorder(tmp_path / "retry.jsonl"),
        evidence_dir=tmp_path,
        sleeper=delays.append,
    ).run({"member_id": "DEMO-2002", "delivery_method": "Paper"})

    assert result.status == ResultStatus.SUCCESS
    assert result.metrics.retries == 1
    assert surface.postcondition_checks == 2
    assert surface.actions == 1
    assert delays == [0.125]


def test_retry_policy_does_not_retry_unclassified_failure(live_project, tmp_path) -> None:
    artifact = _single_click_artifact(live_project)
    artifact.steps[0].retry.max_attempts = 3
    artifact.steps[0].retry.recoverable_codes = []
    surface = RetrySurface(location=artifact.target.entrypoint, transient_failures=3)
    delays: list[float] = []

    result = ReplayEngine(
        artifact=artifact,
        surface=surface,
        recorder=EvidenceRecorder(tmp_path / "no-retry.jsonl"),
        evidence_dir=tmp_path,
        sleeper=delays.append,
    ).run({"member_id": "DEMO-2002", "delivery_method": "Paper"})

    assert result.status == ResultStatus.FAILED
    assert result.error is not None
    assert result.error.code == "POSTCONDITION_NOT_MET"
    assert result.metrics.retries == 0
    assert surface.postcondition_checks == 1
    assert surface.actions == 1
    assert delays == []
