from __future__ import annotations

from urllib.parse import urlparse

from capability_runtime.contracts import RISK_ORDER, Action, CapabilityPolicy, RiskClass


class PolicyViolation(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class PolicyEngine:
    def __init__(self, policy: CapabilityPolicy) -> None:
        self.policy = policy

    def check_location(self, location: str) -> None:
        parsed = urlparse(location)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self.policy.allowed_origins:
            raise PolicyViolation("ORIGIN_NOT_ALLOWED", f"origin is not allowlisted: {origin}")
        if not any(parsed.path.startswith(prefix) for prefix in self.policy.allowed_route_prefixes):
            raise PolicyViolation("ROUTE_NOT_ALLOWED", f"route is not allowlisted: {parsed.path}")

    def check_action(
        self, action: Action, risk: RiskClass, *, human_confirmed: bool = False
    ) -> None:
        if action.type not in self.policy.allowed_actions:
            raise PolicyViolation("ACTION_NOT_ALLOWED", f"action is not allowlisted: {action.type}")
        if RISK_ORDER[risk] > RISK_ORDER[self.policy.maximum_risk]:
            raise PolicyViolation("RISK_EXCEEDS_POLICY", f"risk class is blocked: {risk}")
        if risk in self.policy.human_confirmation_for and not human_confirmed:
            raise PolicyViolation(
                "HUMAN_CONFIRMATION_REQUIRED", f"{risk} requires human confirmation"
            )
