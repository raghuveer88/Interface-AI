from __future__ import annotations

import json

from capability_runtime.evidence import EvidenceRecorder
from capability_runtime.redaction import Redactor


def test_redactor_removes_credentials_and_demo_member_ids() -> None:
    synthetic_credential = "sk" + "-examplecredential123456"
    value = Redactor().value(
        {
            "api_key": "should-never-survive",
            "message": f"member DEMO-1007 used {synthetic_credential}",
        }
    )
    assert value["api_key"] == "[REDACTED_SECRET]"
    assert "DEMO-1007" not in value["message"]
    assert synthetic_credential not in value["message"]


def test_evidence_redacts_before_writing(tmp_path) -> None:
    path = tmp_path / "evidence.jsonl"
    EvidenceRecorder(path).record(
        "test",
        run_id="run_1",
        actor="automation",
        details={"member_id": "DEMO-2002", "authorization": "Bearer unsafe"},
    )
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["details"]["member_id"] == "[REDACTED_MEMBER_ID]"
    assert record["details"]["authorization"] == "[REDACTED_SECRET]"
