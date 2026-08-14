from __future__ import annotations

import pytest

from capability_runtime.contracts import (
    Action,
    ActionType,
    CapabilityPolicy,
    InputParameter,
    RiskClass,
    Sensitivity,
    ValueType,
    render_template,
)
from capability_runtime.policy import PolicyEngine, PolicyViolation


def test_invocation_contract_coerces_and_rejects_unknown_inputs(live_project) -> None:
    values = live_project.artifact.validate_invocation(
        {"member_id": "DEMO-2002", "delivery_method": "Paper"}
    )
    assert values == {"member_id": "DEMO-2002", "delivery_method": "Paper"}

    with pytest.raises(ValueError, match="unknown inputs"):
        live_project.artifact.validate_invocation(
            {
                "member_id": "DEMO-2002",
                "delivery_method": "Paper",
                "unreviewed": "value",
            }
        )


def test_input_contract_rejects_secrets() -> None:
    with pytest.raises(ValueError, match="secret values"):
        InputParameter(
            name="password",
            value_type=ValueType.STRING,
            description="A value that must never enter an artifact.",
            sensitivity=Sensitivity.SECRET,
        )


def test_template_rendering_is_explicit() -> None:
    assert render_template("member={{member_id}}", {"member_id": "DEMO-2002"}) == (
        "member=DEMO-2002"
    )


def test_policy_blocks_unlisted_origin_and_irreversible_action() -> None:
    policy = CapabilityPolicy(
        allowed_origins=["http://127.0.0.1:8765"],
        allowed_route_prefixes=["/"],
        allowed_actions={ActionType.CLICK, ActionType.NAVIGATE},
        maximum_risk=RiskClass.REVERSIBLE,
        human_confirmation_for={RiskClass.IRREVERSIBLE},
    )
    engine = PolicyEngine(policy)
    with pytest.raises(PolicyViolation, match="origin is not allowlisted"):
        engine.check_location("https://example.com/")
    with pytest.raises(PolicyViolation, match="risk class is blocked"):
        engine.check_action(
            Action(type=ActionType.NAVIGATE, value="http://127.0.0.1:8765/"),
            RiskClass.IRREVERSIBLE,
        )
