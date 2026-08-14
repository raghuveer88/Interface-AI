from __future__ import annotations

from pathlib import Path

from capability_runtime.contracts import CapabilityArtifact


class ArtifactStore:
    def save(self, artifact: CapabilityArtifact, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            artifact.model_dump_json(indent=2, exclude_none=True) + "\n",
            encoding="utf-8",
        )
        return path

    def load(self, path: Path) -> CapabilityArtifact:
        return CapabilityArtifact.model_validate_json(path.read_text(encoding="utf-8"))
