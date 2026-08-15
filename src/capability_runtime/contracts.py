from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SurfaceType(StrEnum):
    WEB = "web"
    DESKTOP = "desktop"


class ActionType(StrEnum):
    CLICK = "click"
    TYPE = "type"
    SELECT = "select"
    PRESS_KEY = "press_key"
    NAVIGATE = "navigate"


class LocatorStrategy(StrEnum):
    ROLE = "role"
    LABEL = "label"
    TEXT = "text"
    ATTRIBUTE = "attribute"
    CSS = "css"


class RiskClass(StrEnum):
    READ_ONLY = "read_only"
    REVERSIBLE = "reversible"
    IRREVERSIBLE = "irreversible"


RISK_ORDER = {
    RiskClass.READ_ONLY: 0,
    RiskClass.REVERSIBLE: 1,
    RiskClass.IRREVERSIBLE: 2,
}


class ValueType(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    ENUM = "enum"


class Sensitivity(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    RESTRICTED = "restricted"
    SECRET = "secret"


class ConditionKind(StrEnum):
    TARGET_VISIBLE = "target_visible"
    TARGET_VALUE_EQUALS = "target_value_equals"
    TEXT_VISIBLE = "text_visible"
    URL_MATCHES = "url_matches"


class ResultStatus(StrEnum):
    SUCCESS = "success"
    BUSINESS_OUTCOME = "business_outcome"
    FAILED = "failed"
    ESCALATED = "escalated"


class ErrorCategory(StrEnum):
    BUSINESS = "business_outcome"
    RECOVERABLE = "recoverable_condition"
    HARD_FAILURE = "hard_failure"
    POLICY = "policy_violation"


class Ownership(StrEnum):
    AUTOMATION = "automation"
    HUMAN = "human"
    RELEASED = "released"


class LocatorCandidate(StrictModel):
    strategy: LocatorStrategy
    value: str = Field(min_length=1, max_length=300)
    role: str | None = Field(default=None, max_length=80)
    attribute: str | None = Field(default=None, max_length=80)
    exact: bool = True
    stability: Literal["high", "medium", "low"] = "medium"
    robustness_reason: str = Field(default="", max_length=300)

    @model_validator(mode="after")
    def validate_shape(self) -> LocatorCandidate:
        if self.strategy == LocatorStrategy.ROLE and not self.role:
            raise ValueError("role locators require a role")
        if self.strategy == LocatorStrategy.ATTRIBUTE and not self.attribute:
            raise ValueError("attribute locators require an attribute name")
        if not self.robustness_reason:
            self.robustness_reason = {
                LocatorStrategy.ROLE: (
                    "Accessible role and name are preferred because they survive many "
                    "markup changes."
                ),
                LocatorStrategy.LABEL: (
                    "An associated field label reflects operator-visible meaning rather "
                    "than layout."
                ),
                LocatorStrategy.TEXT: (
                    "Visible control text is reviewable but may require a more specific fallback."
                ),
                LocatorStrategy.ATTRIBUTE: (
                    "An application-owned attribute is useful when semantic markup is incomplete."
                ),
                LocatorStrategy.CSS: (
                    "A structural selector is retained as a bounded fallback after "
                    "semantic strategies."
                ),
            }[self.strategy]
        return self


class TargetDescriptor(StrictModel):
    semantic_name: str = Field(min_length=1, max_length=160)
    candidates: list[LocatorCandidate] = Field(min_length=1)
    frame_path: list[LocatorCandidate] = Field(default_factory=list)
    expected_count: int = Field(default=1, ge=1, le=10)


class Action(StrictModel):
    type: ActionType
    target: TargetDescriptor | None = None
    value: str | None = Field(default=None, max_length=500)
    key: str | None = Field(default=None, max_length=40)

    @model_validator(mode="after")
    def validate_action_arguments(self) -> Action:
        targeted = {ActionType.CLICK, ActionType.TYPE, ActionType.SELECT, ActionType.PRESS_KEY}
        if self.type in targeted and self.target is None:
            raise ValueError(f"{self.type} requires a target")
        if (
            self.type in {ActionType.TYPE, ActionType.SELECT, ActionType.NAVIGATE}
            and self.value is None
        ):
            raise ValueError(f"{self.type} requires a value")
        if self.type == ActionType.PRESS_KEY and not self.key:
            raise ValueError("press_key requires a key")
        return self


class Condition(StrictModel):
    kind: ConditionKind
    expected: str = Field(min_length=1, max_length=500)
    target: TargetDescriptor | None = None
    timeout_ms: int = Field(default=5_000, ge=100, le=60_000)

    @model_validator(mode="after")
    def validate_condition_target(self) -> Condition:
        targeted = {ConditionKind.TARGET_VISIBLE, ConditionKind.TARGET_VALUE_EQUALS}
        if self.kind in targeted and self.target is None:
            raise ValueError(f"{self.kind} requires a target")
        return self


class RetryPolicy(StrictModel):
    max_attempts: int = Field(default=1, ge=1, le=3)
    backoff_ms: int = Field(default=250, ge=0, le=5_000)
    recoverable_codes: list[str] = Field(default_factory=list)


class CapabilityStep(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    description: str = Field(min_length=1, max_length=240)
    action: Action
    preconditions: list[Condition] = Field(default_factory=list)
    postconditions: list[Condition] = Field(default_factory=list)
    retry: RetryPolicy = Field(default_factory=RetryPolicy)
    risk: RiskClass = RiskClass.REVERSIBLE


class InputParameter(StrictModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    value_type: ValueType
    description: str = Field(min_length=1, max_length=240)
    required: bool = True
    default: Any | None = None
    enum_values: list[str] = Field(default_factory=list)
    pattern: str | None = None
    sensitivity: Sensitivity = Sensitivity.INTERNAL

    @model_validator(mode="after")
    def validate_enum(self) -> InputParameter:
        if self.value_type == ValueType.ENUM and not self.enum_values:
            raise ValueError("enum parameters require enum_values")
        if self.pattern:
            re.compile(self.pattern)
        if self.sensitivity == Sensitivity.SECRET:
            raise ValueError("secret values may not be capability inputs")
        return self


class OutputField(StrictModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    value_type: ValueType
    description: str = Field(min_length=1, max_length=240)
    target: TargetDescriptor
    sensitivity: Sensitivity = Sensitivity.INTERNAL


class TargetApplication(StrictModel):
    vendor: str = Field(min_length=1, max_length=100)
    product: str = Field(min_length=1, max_length=100)
    surface_type: SurfaceType
    entrypoint: str

    @model_validator(mode="after")
    def validate_entrypoint(self) -> TargetApplication:
        parsed = urlparse(self.entrypoint)
        if self.surface_type == SurfaceType.WEB and parsed.scheme not in {"http", "https"}:
            raise ValueError("web entrypoints must use http or https")
        return self


class Compatibility(StrictModel):
    vendor_product: str
    tested_versions: list[str]
    tenant_scope: Literal["vendor_base", "tenant_override"] = "vendor_base"
    observation_fingerprint: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")


class CapabilityPolicy(StrictModel):
    allowed_origins: list[str] = Field(min_length=1)
    allowed_route_prefixes: list[str] = Field(default_factory=lambda: ["/"])
    allowed_actions: set[ActionType]
    maximum_risk: RiskClass = RiskClass.REVERSIBLE
    human_confirmation_for: set[RiskClass] = Field(default_factory=lambda: {RiskClass.IRREVERSIBLE})
    max_steps: int = Field(default=12, ge=1, le=50)


class ArtifactMetadata(StrictModel):
    artifact_version: int = Field(default=1, ge=1)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    discovery_run_id: str
    discovery_provider: str
    discovery_model: str
    discovery_model_calls: int = Field(ge=1)
    goal_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    approved: bool = False


class KnownOutcome(StrictModel):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,63}$")
    category: ErrorCategory
    condition: Condition
    message: str
    recovery_action: Action | None = None
    requires_human: bool = False

    @model_validator(mode="after")
    def validate_recovery(self) -> KnownOutcome:
        if self.category == ErrorCategory.RECOVERABLE:
            if self.recovery_action is None and not self.requires_human:
                raise ValueError("recoverable outcomes need an action or human intervention")
        elif self.recovery_action is not None or self.requires_human:
            raise ValueError("only recoverable outcomes can define recovery")
        return self


class CapabilityArtifact(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    capability_id: str = Field(pattern=r"^[a-z][a-z0-9_.-]{2,79}$")
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=500)
    target: TargetApplication
    compatibility: Compatibility
    inputs: list[InputParameter]
    outputs: list[OutputField]
    policy: CapabilityPolicy
    steps: list[CapabilityStep] = Field(min_length=1)
    success_condition: Condition
    known_outcomes: list[KnownOutcome] = Field(default_factory=list)
    metadata: ArtifactMetadata

    @model_validator(mode="after")
    def validate_contract(self) -> CapabilityArtifact:
        input_names = [item.name for item in self.inputs]
        if len(input_names) != len(set(input_names)):
            raise ValueError("input names must be unique")
        output_names = [item.name for item in self.outputs]
        if len(output_names) != len(set(output_names)):
            raise ValueError("output names must be unique")
        step_ids = [step.id for step in self.steps]
        if len(step_ids) != len(set(step_ids)):
            raise ValueError("step ids must be unique")
        if len(self.steps) > self.policy.max_steps:
            raise ValueError("artifact steps exceed policy max_steps")
        known = set(input_names)
        for value in _templatable_values(self):
            unknown = set(find_placeholders(value)) - known
            if unknown:
                raise ValueError(f"unknown input placeholders: {sorted(unknown)}")
        return self

    def validate_invocation(self, supplied: dict[str, Any]) -> dict[str, Any]:
        specs = {spec.name: spec for spec in self.inputs}
        unknown = supplied.keys() - specs.keys()
        if unknown:
            raise ValueError(f"unknown inputs: {', '.join(sorted(unknown))}")

        validated: dict[str, Any] = {}
        for name, spec in specs.items():
            if name not in supplied:
                if spec.required and spec.default is None:
                    raise ValueError(f"missing required input: {name}")
                validated[name] = spec.default
                continue
            value = coerce_value(spec, supplied[name])
            if spec.enum_values and str(value) not in spec.enum_values:
                choices = ", ".join(spec.enum_values)
                raise ValueError(f"{name} must be one of: {choices}")
            if spec.pattern and not re.fullmatch(spec.pattern, str(value)):
                raise ValueError(f"{name} does not match the required format")
            validated[name] = value
        return validated


def coerce_value(spec: InputParameter, value: Any) -> Any:
    try:
        if spec.value_type == ValueType.INTEGER:
            return int(value)
        if spec.value_type == ValueType.NUMBER:
            return float(value)
        if spec.value_type == ValueType.BOOLEAN:
            if isinstance(value, bool):
                return value
            normalized = str(value).lower()
            if normalized not in {"true", "false"}:
                raise ValueError
            return normalized == "true"
        return str(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{spec.name} must be {spec.value_type}") from exc


PLACEHOLDER_PATTERN = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")


def find_placeholders(value: str) -> list[str]:
    return PLACEHOLDER_PATTERN.findall(value)


def render_template(value: str | None, inputs: dict[str, Any]) -> str | None:
    if value is None:
        return None

    def replace(match: re.Match[str]) -> str:
        return str(inputs[match.group(1)])

    return PLACEHOLDER_PATTERN.sub(replace, value)


class RunError(StrictModel):
    category: ErrorCategory
    code: str
    message: str
    step_id: str | None = None
    expected: str | None = None
    observed: str | None = None
    evidence_path: str | None = None


class RunMetrics(StrictModel):
    duration_ms: int = Field(ge=0)
    steps_attempted: int = Field(ge=0)
    retries: int = Field(ge=0)
    recoveries: int = Field(ge=0)
    handoffs: int = Field(ge=0)
    model_calls: Literal[0] = 0


class RunResult(StrictModel):
    run_id: str
    capability_id: str
    status: ResultStatus
    outputs: dict[str, Any] = Field(default_factory=dict)
    outcome_code: str | None = None
    error: RunError | None = None
    intervention: InterventionRequest | None = None
    metrics: RunMetrics


class InterventionRequest(StrictModel):
    intervention_id: str
    run_id: str
    capability_id: str
    step_id: str
    reason_code: str
    reason: str
    ownership: Ownership
    screenshot_path: str | None = None
    current_location: str
    context: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def _templatable_values(artifact: CapabilityArtifact) -> list[str]:
    """Return only artifact fields that replay actually renders as templates."""
    values: list[str] = []
    for step in artifact.steps:
        values.extend(value for value in (step.action.value, step.action.key) if value)
        values.extend(condition.expected for condition in step.preconditions)
        values.extend(condition.expected for condition in step.postconditions)
    values.append(artifact.success_condition.expected)
    for outcome in artifact.known_outcomes:
        values.append(outcome.condition.expected)
        if outcome.recovery_action:
            values.extend(
                value
                for value in (outcome.recovery_action.value, outcome.recovery_action.key)
                if value
            )
    return values


RunResult.model_rebuild()
