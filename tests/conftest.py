from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from capability_runtime.compiler import (
    CapabilityCompiler,
    demo_discovery_policy,
    demo_success_condition,
)
from capability_runtime.contracts import CapabilityArtifact
from capability_runtime.demo_app import DemoServer
from capability_runtime.discovery import DiscoveryAgent, FakeDiscoveryModel
from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.surface import BrowserSurface


@dataclass
class LiveProject:
    artifact: CapabilityArtifact
    base_url: str
    discovery_model: FakeDiscoveryModel
    root: Path


@pytest.fixture(scope="session")
def live_project(tmp_path_factory: pytest.TempPathFactory) -> LiveProject:
    root = tmp_path_factory.mktemp("live-project")
    with DemoServer(port=0) as server:
        target = server.base_url + "/"
        model = FakeDiscoveryModel(member_id="DEMO-1007", delivery_method="Paperless")
        with BrowserSurface(headless=True, session_id="test-discovery-session") as surface:
            surface.start(target)
            run = DiscoveryAgent(
                model=model,
                surface=surface,
                policy=demo_discovery_policy(target),
                recorder=EvidenceRecorder(root / "discovery.jsonl"),
                success_condition=demo_success_condition(),
            ).run(
                goal=(
                    "Find member DEMO-1007, open the savings account, set statement delivery "
                    "to Paperless, and stop at review."
                ),
                inputs={"member_id": "DEMO-1007", "delivery_method": "Paperless"},
            )
        artifact = CapabilityCompiler().compile(run, entrypoint=target)
        yield LiveProject(
            artifact=artifact,
            base_url=server.base_url,
            discovery_model=model,
            root=root,
        )
