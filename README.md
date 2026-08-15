# Capability Runtime

Capability Runtime discovers a UI workflow with a model, compiles the successful run into a typed and reviewable capability, then replays that capability with no model in the decision loop. The separation matters in back-office financial software: discovery can be exploratory, while routine execution needs bounded actions, explicit checkpoints, predictable cost, and debuggable outcomes.

The repository contains one complete vertical slice against **LedgerDesk**, a local legacy-style training surface with synthetic data. The workflow finds a member, opens savings, stages a statement-delivery preference, and stops before any irreversible commit.

![Verified discovery checkpoint](docs/images/discovery-review.png)

## Architecture

```mermaid
flowchart LR
    Caller[Caller / CLI]
    Model[OpenAI discovery model]
    Discover[Discovery loop]
    Compiler[Capability compiler]
    Artifact[(Versioned artifact)]
    Replay[Deterministic replay]
    Policy[Policy + redaction]
    Surface[Surface adapter]
    Session[Same live session]
    Evidence[(Evidence)]
    Human[Human operator]

    Caller --> Discover
    Model -->|structured next action| Discover
    Discover --> Compiler --> Artifact
    Caller --> Replay
    Artifact --> Replay
    Discover --> Policy
    Replay --> Policy
    Discover --> Surface
    Replay --> Surface --> Session
    Session --> Evidence
    Discover -->|intervention request| Human
    Replay -->|intervention request| Human
    Human -->|control lease / resume| Session
```

Discovery observes visible text and interactive controls across the page and its frames. The observation layer builds ranked semantic locator candidates, and the model may select only an observed control reference and an allowlisted action. The compiler preserves those targets, replaces concrete inputs with parameters, attaches checks, strips raw transcript data, and validates the result. Replay accepts only the saved artifact and invocation inputs; `ReplayEngine` has no model dependency and always reports `model_calls: 0`.

The OpenAI integration follows the official [Structured Outputs pattern for the Responses API](https://developers.openai.com/api/docs/guides/structured-outputs) and sits behind a small `DiscoveryModel` protocol. Tests use a fake discovery model against the same live browser surface, so they incur no API cost.

## Key design decisions

- Targets are semantic, ordered candidates rather than one CSS selector. Role/name and labels lead; stable attributes, text, and structural CSS are reviewed fallbacks. Every candidate records stability and a robustness reason.
- A successful model trace is not replayed directly. The compiler parameterizes it and emits a strict Pydantic contract with inputs, outputs, policy, conditions, known outcomes, compatibility, and provenance.
- Replay checks all live frame origins, resolves exactly one visible control, executes fixed actions, and verifies preconditions, postconditions, and the final checkpoint. It never asks a model to recover.
- `MEMBER_NOT_FOUND` and other target-application outcomes are separate from platform failures. Known notices have bounded recorded recovery; unresolved states carry step, expected/observed state, screenshot, and redacted DOM evidence.
- Discovery and replay handoff use the same control-lease transfer over the existing surface session. The intervention, human action, and automation resume events share one session ID.
- The demo ends at review. The policy caps risk at reversible actions, and credentials exist only in the discovery process environment.

See [REPORT.md](REPORT.md) for the trade-offs, schema rationale, multi-tenant extension, and cut line.

## Demo workflow

The default goal is:

> Find member DEMO-1007, open their savings account, set statement delivery to Paperless, and stop at review.

LedgerDesk uses a named iframe, ordinary labels and names, table-based account results, delayed frame navigation, a not-found state, and a supervisor challenge. It contains no real accounts or PII.

## Prerequisites and setup

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- An OpenAI API key only for genuine discovery

```bash
uv sync --extra dev
uv run playwright install chromium
```

Set credentials in the process environment. Do not put them in commands, screenshots, logs, or repository files. `.env` is gitignored but the application intentionally does not load credential files.

PowerShell:

```powershell
$env:OPENAI_API_KEY = "<set through your local secret workflow>"
$env:OPENAI_MODEL = "gpt-4o-mini"
```

Bash:

```bash
export OPENAI_API_KEY="<set through your local secret workflow>"
export OPENAI_MODEL="gpt-4o-mini"
```

`.env.example` documents the two names with blank values. Normal replay needs neither variable.

## Run genuine discovery

This starts the embedded app, opens a real Chromium session, runs the OpenAI observe/decide/act loop, verifies the review checkpoint, and compiles the artifact.

```bash
uv run capability-runtime discover --provider openai --goal "Find member DEMO-1007, open their savings account, set statement delivery to Paperless, and stop at review." --member-id DEMO-1007 --delivery-method Paperless --artifact-out evidence/capability.json --evidence-log evidence/discovery-openai.jsonl --screenshot docs/images/discovery-review.png
```

For a cost-free development run, substitute `--provider fake`. Fake evidence is labeled `llm_backed: false` and is not presented as the required genuine run.

Discovery has a 120-second overall wall-clock bound by default; configure it with `--discovery-timeout-seconds`. If the model escalates or the loop detects repeated invalid decisions, premature completion, repeated actions, or no progress, the same live session can be handed to a person with `--operator interactive --headed`. The intervention carries the goal (redacted at the evidence boundary) and its hash, current discovery sequence and state fingerprint, frame locations, recent value-free actions, reason, URL, and screenshot.

## Deterministic replay

Replay the discovered capability with different inputs. This command makes zero LLM calls and does not require `OPENAI_API_KEY` or `OPENAI_MODEL`.

```bash
uv run capability-runtime replay evidence/capability.json --input member_id=DEMO-2002 --input delivery_method=Paper --evidence-log evidence/replay-success.jsonl --evidence-dir evidence/runs --screenshot docs/images/replay-success.png
```

The structured success result includes extracted outputs and measured runtime metadata:

```json
{
  "status": "success",
  "outputs": {
    "account_type": "Savings",
    "delivery_method": "Paper",
    "member_reference": "•••• 2002",
    "review_status": "Ready for authorized review"
  },
  "metrics": {"model_calls": 0, "handoffs": 0}
}
```

![Successful zero-model replay](docs/images/replay-success.png)

## Exceptional outcome

`DEMO-4040` is intentionally absent. The command exits normally with `status: business_outcome` and `outcome_code: MEMBER_NOT_FOUND`; it does not turn a valid domain answer into a crash.

```bash
uv run capability-runtime replay evidence/capability.json --input member_id=DEMO-4040 --input delivery_method=Paperless --evidence-log evidence/replay-not-found.jsonl --evidence-dir evidence/runs
```

## Human handoff

The repeatable evidence command triggers a supervisor challenge, atomically transfers the live-session lease to a minimal operator adapter, records its action, returns ownership, and resumes the original replay:

```bash
uv run capability-runtime handoff-demo evidence/capability.json --evidence-log evidence/handoff.jsonl --evidence-dir evidence/runs --screenshot docs/images/handoff-complete.png
```

For a person to operate the same visible browser session, add `--interactive`. Automation pauses until the operator signals resume in the terminal.

![Human-control intervention in the same session](docs/images/human-handoff.png)

The committed handoff evidence uses the repeatable demo operator and says so; the lease, same-session transfer, context, actor attribution, and resume path are real.

The same coordinator is also wired into discovery. `evidence/discovery-handoff.jsonl` is a cost-free real-browser run in which the fake discovery model reaches the supervisor challenge, requests help, cedes the existing session to the scripted operator, re-observes after resume, and completes discovery. The fake provider is identified plainly; it proves the discovery control-transfer mechanism, not genuine LLM use.

## Injected hard failure

This demo replaces the first target in memory with a retired control name. Replay stops before acting and writes a screenshot plus redacted DOM snapshot. The saved capability is not modified.

```bash
uv run capability-runtime replay evidence/capability.json --input member_id=DEMO-2002 --input delivery_method=Paperless --inject-missing-target --evidence-log evidence/replay-failure.jsonl --evidence-dir evidence/runs
```

## Capability artifact

The saved artifact is JSON for easy review and strict runtime validation. This excerpt omits most fields:

```json
{
  "schema_version": "1.0",
  "capability_id": "ledgerdesk.statement_delivery.review",
  "inputs": [
    {"name": "member_id", "value_type": "string", "sensitivity": "restricted"},
    {"name": "delivery_method", "value_type": "enum", "enum_values": ["Paper", "Paperless"]}
  ],
  "steps": [{
    "id": "step_01",
    "action": {
      "type": "type",
      "value": "{{member_id}}",
      "target": {
        "semantic_name": "Member ID",
        "candidates": [
          {"strategy": "role", "role": "textbox", "value": "Member ID", "stability": "high"},
          {"strategy": "label", "value": "Member ID", "stability": "high"},
          {"strategy": "attribute", "attribute": "name", "value": "member_id", "stability": "medium"}
        ]
      }
    }
  }]
}
```

![Validated capability artifact](docs/images/artifact-inspector.png)

Inspect the complete contract without launching a browser:

```bash
uv run capability-runtime inspect evidence/capability.json
```

## Tests and checks

```bash
uv run pytest -q
uv run ruff check src tests scripts
uv run mypy src scripts
```

The integration tests launch the actual local HTTP app and Chromium. They cover live fake-model discovery, an overall discovery timeout, discovery and replay same-session handoff, parameterization, complete placeholder validation, replay with new inputs, zero model calls, classified retry/backoff behavior, not-found, automatic notice recovery, and a missing-control hard failure with screenshot/DOM evidence. No test makes an OpenAI API call.

## Evidence

[evidence/README.md](evidence/README.md) maps each published file to its scenario. The JSONL recorder writes redacted events at generation time; it does not post-process a raw sensitive log. The genuine compiled artifact stores placeholders and a goal hash rather than concrete discovery data or model messages.

## Repository structure

```text
src/capability_runtime/
  contracts.py       strict capability, condition, result, and intervention types
  discovery.py       model protocol, OpenAI/fake providers, bounded discovery loop
  compiler.py        trace-to-capability compilation and sanitization
  replay.py          deterministic execution and error/outcome handling
  surface.py         surface protocol and Playwright browser adapter
  policy.py          origin, route, action, and risk enforcement
  handoff.py         control lease, intervention routing, operator adapters
  evidence.py        redacted JSONL and failure snapshot recording
  demo_app.py        embedded synthetic LedgerDesk surface
tests/                unit and real-browser integration tests
scripts/              repeatable artifact-inspector evidence capture
evidence/             genuine discovery, replay, exception, and handoff artifacts
docs/images/          screenshots from the running project
REPORT.md             design discussion using the assignment headings
```
