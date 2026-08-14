from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any


class Redactor:
    """Redacts publishable evidence at the serialization boundary."""

    _sensitive_keys = re.compile(
        r"(?:api[_-]?key|authorization|cookie|credential|password|secret|token)", re.I
    )
    _patterns = (
        (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "[REDACTED_API_KEY]"),
        (re.compile(r"\bDEMO-[A-Z0-9-]{3,}\b"), "[REDACTED_MEMBER_ID]"),
        (re.compile(r"\b\d{9,18}\b"), "[REDACTED_IDENTIFIER]"),
        (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._-]+"), r"\1[REDACTED_TOKEN]"),
    )

    def text(self, value: str) -> str:
        redacted = value
        for pattern, replacement in self._patterns:
            redacted = pattern.sub(replacement, redacted)
        return redacted

    def value(self, value: Any, key: str | None = None) -> Any:
        if key and self._sensitive_keys.search(key):
            return "[REDACTED_SECRET]"
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Mapping):
            return {str(k): self.value(v, str(k)) for k, v in value.items()}
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            return [self.value(item) for item in value]
        return value
