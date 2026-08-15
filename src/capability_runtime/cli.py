from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

import typer

from capability_runtime.compiler import (
    CapabilityCompiler,
    demo_discovery_policy,
    demo_success_condition,
)
from capability_runtime.contracts import LocatorCandidate, LocatorStrategy, ResultStatus
from capability_runtime.demo_app import DemoServer
from capability_runtime.discovery import (
    DiscoveryAgent,
    DiscoveryModel,
    DiscoveryStopped,
    FakeDiscoveryModel,
    OpenAIDiscoveryModel,
)
from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.handoff import (
    HandoffCoordinator,
    HumanOperator,
    InteractiveBrowserOperator,
    ScriptedDemoOperator,
)
from capability_runtime.replay import ReplayEngine
from capability_runtime.store import ArtifactStore
from capability_runtime.surface import BrowserSurface

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Discover, compile, and deterministically replay computer-use capabilities.",
)


@app.command()
def discover(
    goal: Annotated[str, typer.Option(help="Natural-language goal for the live target surface.")],
    target: Annotated[
        str,
        typer.Option(help="Allowed application entrypoint."),
    ] = "http://127.0.0.1:8765/",
    member_id: Annotated[str, typer.Option(help="Synthetic member identifier.")] = "DEMO-1007",
    delivery_method: Annotated[
        str,
        typer.Option(help="Delivery option to stage: Paper or Paperless."),
    ] = "Paperless",
    provider: Annotated[
        str,
        typer.Option(help="Discovery model provider: openai or fake."),
    ] = "openai",
    artifact_out: Annotated[
        Path,
        typer.Option(help="Path for the compiled capability artifact."),
    ] = Path("artifacts/statement-delivery.json"),
    evidence_log: Annotated[
        Path,
        typer.Option(help="Redacted JSONL discovery evidence."),
    ] = Path("evidence/discovery-run.jsonl"),
    screenshot: Annotated[
        Path,
        typer.Option(help="Screenshot captured at the verified discovery checkpoint."),
    ] = Path("evidence/discovery-checkpoint.png"),
    evidence_dir: Annotated[
        Path,
        typer.Option(help="Directory for discovery intervention screenshots."),
    ] = Path("evidence/runs"),
    discovery_timeout_seconds: Annotated[
        float,
        typer.Option(min=0.1, help="Overall wall-clock bound for discovery."),
    ] = 120.0,
    operator: Annotated[
        str,
        typer.Option(help="Discovery handoff operator: none, scripted, or interactive."),
    ] = "none",
    headless: Annotated[bool, typer.Option("--headless/--headed")] = True,
    start_demo: Annotated[
        bool,
        typer.Option("--start-demo/--no-start-demo", help="Start the embedded demo application."),
    ] = True,
) -> None:
    """Run a model-driven observe/decide/act loop and compile its successful trace."""
    if delivery_method not in {"Paper", "Paperless"}:
        raise typer.BadParameter("delivery method must be Paper or Paperless")
    model: DiscoveryModel
    if provider == "openai":
        try:
            model = OpenAIDiscoveryModel.from_environment()
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
    elif provider == "fake":
        model = FakeDiscoveryModel(member_id=member_id, delivery_method=delivery_method)
    else:
        raise typer.BadParameter("provider must be openai or fake")

    inputs = {"member_id": member_id, "delivery_method": delivery_method}
    recorder = EvidenceRecorder(evidence_log)
    human = _operator(operator)
    if operator == "interactive" and headless:
        raise typer.BadParameter("interactive handoff requires --headed")
    with (
        _maybe_demo_server(target, start=start_demo),
        BrowserSurface(headless=headless, session_id="discovery-live-session") as surface,
    ):
        surface.start(target)
        coordinator = HandoffCoordinator(
            recorder=recorder,
            evidence_dir=evidence_dir,
            operator=human,
        )
        agent = DiscoveryAgent(
            model=model,
            surface=surface,
            policy=demo_discovery_policy(target),
            recorder=recorder,
            success_condition=demo_success_condition(),
            discovery_timeout_seconds=discovery_timeout_seconds,
            handoff=coordinator,
        )
        try:
            run = agent.run(goal=goal, inputs=inputs)
        except DiscoveryStopped as exc:
            recorder.record(
                "discovery_stopped",
                run_id=agent.run_id or "discovery_uncompiled",
                actor="automation",
                details={"code": exc.code, "message": str(exc)},
            )
            raise typer.Exit(code=2) from exc
        surface.capture_screenshot(screenshot)
        recorder.record(
            "discovery_evidence_captured",
            run_id=run.run_id,
            actor="automation",
            details={"screenshot": str(screenshot), "synthetic_data_only": True},
        )
        artifact = CapabilityCompiler().compile(run, entrypoint=target)
        ArtifactStore().save(artifact, artifact_out)
        recorder.record(
            "artifact_compiled",
            run_id=run.run_id,
            actor="compiler",
            details={
                "capability_id": artifact.capability_id,
                "artifact_path": str(artifact_out),
                "steps": len(artifact.steps),
                "concrete_input_values_persisted": False,
            },
        )

    _print_json(
        {
            "status": "success",
            "run_id": run.run_id,
            "provider": run.provider,
            "model": run.model,
            "model_calls": run.model_calls,
            "steps": len(run.actions),
            "artifact": str(artifact_out),
            "evidence": str(evidence_log),
            "screenshot": str(screenshot),
        }
    )


@app.command()
def replay(
    artifact_path: Annotated[Path, typer.Argument(help="Saved capability artifact.")],
    input_values: Annotated[
        list[str] | None,
        typer.Option("--input", help="Invocation input as name=value. Repeat for each input."),
    ] = None,
    evidence_log: Annotated[
        Path,
        typer.Option(help="Redacted JSONL replay evidence."),
    ] = Path("evidence/replay-run.jsonl"),
    evidence_dir: Annotated[
        Path,
        typer.Option(help="Directory for screenshots and failure snapshots."),
    ] = Path("evidence/runs"),
    screenshot: Annotated[
        Path | None,
        typer.Option(help="Optional stable screenshot path after a successful replay."),
    ] = None,
    operator: Annotated[
        str,
        typer.Option(help="Handoff operator: none, scripted, or interactive."),
    ] = "none",
    headless: Annotated[bool, typer.Option("--headless/--headed")] = True,
    start_demo: Annotated[bool, typer.Option("--start-demo/--no-start-demo")] = True,
    inject_missing_target: Annotated[
        bool,
        typer.Option(
            help=(
                "Demo-only: replace the first control with a missing target to prove "
                "failure evidence."
            )
        ),
    ] = False,
) -> None:
    """Replay a capability with zero LLM calls."""
    artifact = ArtifactStore().load(artifact_path)
    if inject_missing_target:
        artifact = artifact.model_copy(deep=True)
        missing = artifact.steps[0].action.target
        assert missing is not None
        missing.candidates = [
            LocatorCandidate(
                strategy=LocatorStrategy.ROLE,
                role="textbox",
                value="Retired member lookup key",
                stability="high",
            )
        ]
        artifact.steps[0].preconditions[0].target = missing
    supplied = _parse_inputs(input_values or [])
    recorder = EvidenceRecorder(evidence_log)
    human = _operator(operator)
    if operator == "interactive" and headless:
        raise typer.BadParameter("interactive handoff requires --headed")

    with (
        _maybe_demo_server(artifact.target.entrypoint, start=start_demo),
        BrowserSurface(headless=headless, session_id="replay-live-session") as surface,
    ):
        surface.start(artifact.target.entrypoint)
        coordinator = HandoffCoordinator(
            recorder=recorder,
            evidence_dir=evidence_dir,
            operator=human,
        )
        result = ReplayEngine(
            artifact=artifact,
            surface=surface,
            recorder=recorder,
            evidence_dir=evidence_dir,
            handoff=coordinator,
        ).run(supplied)
        if screenshot and result.status == ResultStatus.SUCCESS:
            surface.capture_screenshot(screenshot)

    _print_json(result.model_dump(mode="json", exclude_none=True))
    if result.status == ResultStatus.FAILED:
        raise typer.Exit(code=1)
    if result.status == ResultStatus.ESCALATED:
        raise typer.Exit(code=2)


@app.command("handoff-demo")
def handoff_demo(
    artifact_path: Annotated[Path, typer.Argument(help="Saved capability artifact.")],
    evidence_log: Annotated[Path, typer.Option()] = Path("evidence/handoff-run.jsonl"),
    evidence_dir: Annotated[Path, typer.Option()] = Path("evidence/runs"),
    screenshot: Annotated[Path, typer.Option()] = Path("evidence/handoff-complete.png"),
    interactive: Annotated[
        bool,
        typer.Option(
            help="Use a visible browser for a person instead of the repeatable demo operator."
        ),
    ] = False,
) -> None:
    """Trigger a supervisor challenge and transfer the same live session to an operator."""
    operator = "interactive" if interactive else "scripted"
    replay(
        artifact_path=artifact_path,
        input_values=["member_id=DEMO-ESCALATE", "delivery_method=Paperless"],
        evidence_log=evidence_log,
        evidence_dir=evidence_dir,
        screenshot=screenshot,
        operator=operator,
        headless=not interactive,
        start_demo=True,
        inject_missing_target=False,
    )


@app.command()
def inspect(
    artifact_path: Annotated[Path, typer.Argument(help="Saved capability artifact.")],
) -> None:
    """Validate and print a capability contract without starting a browser."""
    artifact = ArtifactStore().load(artifact_path)
    summary = {
        "capability_id": artifact.capability_id,
        "schema_version": artifact.schema_version,
        "description": artifact.description,
        "inputs": [item.model_dump(mode="json") for item in artifact.inputs],
        "outputs": [item.model_dump(mode="json") for item in artifact.outputs],
        "steps": [
            {"id": step.id, "description": step.description, "risk": step.risk}
            for step in artifact.steps
        ],
        "approved": artifact.metadata.approved,
    }
    _print_json(summary)


@app.command()
def serve(
    port: Annotated[int, typer.Option(min=1, max=65535)] = 8765,
) -> None:
    """Run only the synthetic LedgerDesk training surface."""
    typer.echo(f"LedgerDesk demo: http://127.0.0.1:{port}")
    DemoServer(port=port).serve_forever()


def main() -> None:
    app()


def _parse_inputs(values: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in values:
        name, separator, value = item.partition("=")
        if not separator or not name or not value:
            raise typer.BadParameter(f"input must be name=value: {item!r}")
        if name in parsed:
            raise typer.BadParameter(f"input supplied twice: {name}")
        parsed[name] = value
    return parsed


def _operator(name: str) -> HumanOperator | None:
    if name == "none":
        return None
    if name == "scripted":
        return ScriptedDemoOperator()
    if name == "interactive":
        return InteractiveBrowserOperator()
    raise typer.BadParameter("operator must be none, scripted, or interactive")


@contextmanager
def _maybe_demo_server(target: str, *, start: bool) -> Iterator[None]:
    parsed = urlparse(target)
    if start:
        if parsed.hostname not in {"127.0.0.1", "localhost"}:
            raise typer.BadParameter("--start-demo is only valid for localhost targets")
        port = parsed.port or 80
        with DemoServer(host="127.0.0.1", port=port):
            yield
    else:
        yield


def _print_json(value: object) -> None:
    typer.echo(json.dumps(value, indent=2, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
