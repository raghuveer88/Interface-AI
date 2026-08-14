# Design report

## Architecture

The system is a single Python process with deliberately separate discovery and replay paths. Discovery owns a `DiscoveryModel` and runs an observe → decide → validate → act loop against a `SurfaceAdapter`. A successful in-memory trace passes through `CapabilityCompiler`, which selects executed actions, replaces concrete invocation values with typed placeholders, adds checkpoints and known outcomes, and validates the result as a `CapabilityArtifact`. Replay loads only that artifact. `ReplayEngine` has no model parameter or provider import, and every result reports `model_calls: 0`.

Both paths use `BrowserSurface`, a Playwright implementation of the surface contract. The contract exposes observations, intentional actions, target resolution, checkpoint evaluation, evidence capture, and session identity. The artifact contains those surface-level actions rather than Python or Playwright source. This makes Playwright an adapter rather than the capability format. A desktop adapter could interpret the same `click`, `type`, `select`, target, and condition concepts through UI Automation or an accessibility API.

The concrete target is an embedded, synthetic LedgerDesk application. It uses a named iframe, server-rendered pages, tables, duplicated visual structure, and no test IDs on action controls. The workflow finds a member, opens savings, stages a statement-delivery preference, and stops at review. The local target avoids external terms, credentials, and real PII while exercising multi-page state, a frame boundary, business outcomes, and an operator challenge.

OpenAI is behind one small provider boundary and is instantiated only by `discover --provider openai`. It uses the Responses API with a Pydantic response type; the model chooses one observed control reference and one allowlisted action at a time. The fake provider drives the same real browser loop in tests. A single process is enough for this vertical slice: queues, databases, and remote browser infrastructure would add deployment work without improving the contracts being evaluated.

## Artifact schema

`CapabilityArtifact` is a strict, versioned Pydantic contract serialized as reviewable JSON. Its top level includes identity and description, target application, compatibility, typed inputs and outputs, execution policy, ordered steps, success condition, known outcomes, and discovery metadata. Unknown fields are rejected. Step IDs and input/output names must be unique; placeholders are checked against declared inputs; action count cannot exceed policy; secret-class inputs are invalid.

Targets are ordered sets of candidates, not single selectors. A typical target prefers accessibility role + accessible name, then associated label, a stable `name` attribute, visible text, and finally a bounded CSS fallback. Each candidate records a stability rating and a short robustness reason. A `frame_path` identifies the named workspace without embedding Playwright calls. Resolution requires the expected number of visible matches; ambiguity does not result in an arbitrary click.

Inputs declare type, required/default state, enum values or patterns, and sensitivity. Concrete discovery values such as a member ID become `{{member_id}}` in action arguments. Outputs declare type, meaning, sensitivity, and an extraction target. The example returns a masked member reference, account type, requested delivery method, and review status. Restricted outputs are returned to the caller but redacted at the evidence boundary.

Each step has an intentional action, preconditions, postconditions, risk class, timeout-bearing conditions, and a bounded recheck policy. The compiler does not serialize the raw goal, model messages, screenshots, or exploratory observations. It stores a goal hash, run ID, provider/model identity, and model call count for provenance. This explicit compilation boundary is where an exploratory run becomes a production contract.

## Determinism & error handling

Replay validates the artifact and invocation inputs before acting. It checks every live frame origin and route against policy, renders declared placeholders, resolves candidates in recorded order, requires a unique visible control, executes the fixed action sequence, and evaluates pre/postconditions. Timing is state-based: Playwright waits for controls and conditions; postconditions can be rechecked within a bounded policy. There are no fixed sleeps and no model fallback.

The result contract distinguishes `success`, `business_outcome`, `failed`, and `escalated`. `MEMBER_NOT_FOUND`, `VALIDATION_ERROR`, and `PERMISSION_DENIED` are modeled target-application outcomes rather than Python exceptions. A known system notice is recoverable through one policy-checked recorded dismissal. `SESSION_EXPIRED`, policy violations, ambiguous/missing controls, failed checkpoints, and surface errors stop with a code, step, expected state, observed state, screenshot, and redacted DOM snapshot where available. Published evidence includes success, not-found, same-session handoff, and an injected unresolved target with rich failure evidence.

Replay determinism refers to decision logic, not pretending browsers are synchronous. The same validated artifact and inputs select the same actions and outputs. Bounded waits and explicit exceptional states handle runtime variability. UI drift is secondary in this environment: a failed semantic candidate can use a reviewed fallback, while exhaustion or ambiguity fails safely and surfaces evidence.

## Heterogeneity & multi-tenant

The durable seam is `SurfaceAdapter`, not the DOM. A legacy web implementation could add frame/table-aware observation and image anchors while retaining the action and condition contracts. A desktop implementation could translate role/name candidates into Windows UI Automation or macOS accessibility elements; coordinate/image candidates would be a new explicit strategy rather than hidden browser code. Adapter-specific target data can evolve under a new schema version.

The artifact identifies a vendor product separately from a concrete entrypoint and records tested versions, tenant scope, and an observation fingerprint. At scale I would keep a reviewed vendor-base artifact, then apply small typed tenant overrides for entrypoint, branding-related locators, and version constraints. Overrides would be diffable and could not widen policy silently. A preflight observation would compare semantic fingerprints and run checkpoint probes. Compatible tenants reuse the base; known variants select an approved override; an unknown mismatch quarantines replay and starts rediscovery rather than editing the artifact in place.

That design is implemented only to the contract boundary here. There is one browser adapter and one synthetic tenant. Desktop drivers, override storage, fleet rollout, and distributed execution are designed but not claimed as working.

## Escalation & handoff

`HandoffCoordinator` owns a generation-counted `ControlLease`. Automation must hold the lease before each replay action. On the supervisor challenge, replay captures a screenshot and creates a typed `InterventionRequest` carrying run, capability, step, reason, location, session ID, and evidence. The lease atomically moves from `automation` to `human`.

The operator adapter receives the same live `SurfaceAdapter`; no browser or session is recreated. The repeatable demo operator clicks the one-time approval in that session and records the action with actor `human`. The interactive operator instead leaves a headed browser open for a person and waits for an explicit resume signal. On completion, the lease generation advances back to automation, replay checks the original postcondition, and the run continues. Evidence links intervention, human action, and resumption through the same session ID.

The operator UI is intentionally minimal. The real part is control ownership, same-session access, contextual routing, action evidence, and guarded resumption. A production console would authenticate operators, enforce assignment/expiry, stream the remote session, and capture lower-level audited input events.

## Safety

Policy is executable in both discovery and replay. It allowlists origins, route prefixes, and action types; caps steps and maximum risk; and marks irreversible actions for human confirmation. Discovery decisions are schema-validated, must reference a control from the current observation, and may only enter invocation values or known select options. Repeated-action and no-progress detectors bound the loop. The model cannot emit raw Playwright, arbitrary selectors, or unrestricted navigation.

The demo stops before commit, so every recorded action is reversible. Replay would reject an irreversible step because the artifact's maximum risk is reversible. Every main-frame and child-frame URL is checked, preventing an allowlisted shell from delegating actions into an untrusted frame.

Credentials are read only from process environment by the OpenAI discovery provider. They are never included in provider prompts, artifacts, CLI output, or evidence. The evidence recorder recursively redacts credential-shaped fields, bearer values, API-key patterns, member IDs, and long identifiers before serialization. The compiler rejects an artifact if its serialized content triggers redaction. Screenshots contain only synthetic data. This is defense in depth, not a complete financial-data loss prevention system; production would add field-level classifications, encrypted evidence storage, retention controls, access audit, and provider data-governance configuration.

## Cuts

I implemented one browser surface rather than a partial desktop driver because the adapter and artifact seams are the important claim. The operator surface is a CLI/visible-browser adapter, not real-time co-browsing. Artifacts use local JSON files rather than a database, signing service, approval workflow, or deployment registry. The `approved` metadata field is informational; unattended approval gating is not claimed. Multi-tenant overrides and compatibility preflight are represented and described but not implemented.

The discovery observation is structural text plus interactive controls; screenshots are evidence, not model input. For a surface with no useful accessibility or DOM data, the next adapter would add screenshot/image anchors and a multimodal observation while preserving the same policy and compilation boundary. Other next steps are artifact signing and approval, authenticated remote sessions, operator assignment/expiry, encrypted evidence retention, versioned tenant overrides, and replay stability scoring. These are natural extensions after the current end-to-end contracts, not prerequisites for proving them.
