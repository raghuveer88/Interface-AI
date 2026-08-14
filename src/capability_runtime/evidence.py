from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from capability_runtime.redaction import Redactor


class EvidenceRecorder:
    def __init__(self, log_path: Path, *, redactor: Redactor | None = None) -> None:
        self.log_path = log_path
        self.redactor = redactor or Redactor()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        event: str,
        *,
        run_id: str,
        actor: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            "run_id": run_id,
            "event": event,
            "actor": actor,
            "details": self.redactor.value(details or {}),
        }
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n")

    def record_text_snapshot(self, path: Path, content: str) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.redactor.text(content), encoding="utf-8")
        return path


class NullEvidenceRecorder(EvidenceRecorder):
    def __init__(self) -> None:
        super().__init__(Path("NUL"))

    def record(
        self,
        event: str,
        *,
        run_id: str,
        actor: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        return

    def record_text_snapshot(self, path: Path, content: str) -> Path:
        return path
