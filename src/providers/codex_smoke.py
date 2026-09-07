"""Trusted evidence checks shared by the narrowly gated Codex smoke harness."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping

from config import (
    load_persisted_execution_snapshot,
    snapshot_to_primitive,
    verify_execution_snapshot,
)
from config.snapshot import SNAPSHOT_ID_PREFIX


_GENUINE_SNAPSHOT_ID = re.compile(r"^cfgsnap-v1-[0-9a-f]{64}$")


class CodexSmokeEvidenceError(ValueError):
    """Smoke evidence is absent, descriptive-only, or internally inconsistent."""


@dataclass(frozen=True)
class VerifiedSmokeSnapshot:
    snapshot_id: str
    artifact_id: str
    artifact_sha256: str
    invocation_id: str


def verify_smoke_snapshot(
    *,
    store: Any,
    snapshot: Any,
    snapshot_artifact: Mapping[str, Any],
) -> VerifiedSmokeSnapshot:
    """Require a genuine persisted snapshot artifact rather than marker propagation."""

    try:
        verified = verify_execution_snapshot(snapshot)
    except (TypeError, ValueError) as error:
        raise CodexSmokeEvidenceError("smoke snapshot does not verify") from error
    if (
        not verified.snapshot_id.startswith(SNAPSHOT_ID_PREFIX)
        or _GENUINE_SNAPSHOT_ID.fullmatch(verified.snapshot_id) is None
    ):
        raise CodexSmokeEvidenceError("smoke snapshot ID is not content-addressed")
    persisted = load_persisted_execution_snapshot(store, verified.snapshot_id)
    persisted_artifact = store.get_artifact(verified.snapshot_id)
    if (
        snapshot_to_primitive(persisted) != snapshot_to_primitive(verified)
        or persisted_artifact != dict(snapshot_artifact)
        or snapshot_artifact.get("id") != verified.snapshot_id
        or snapshot_artifact.get("kind") != "configuration_snapshot"
        or snapshot_artifact.get("stage") != "pre_provider_invocation"
    ):
        raise CodexSmokeEvidenceError("smoke snapshot artifact does not verify")
    artifact_hash = snapshot_artifact.get("sha256")
    if not isinstance(artifact_hash, str) or re.fullmatch(r"[0-9a-f]{64}", artifact_hash) is None:
        raise CodexSmokeEvidenceError("smoke snapshot artifact hash is invalid")
    return VerifiedSmokeSnapshot(
        snapshot_id=verified.snapshot_id,
        artifact_id=str(snapshot_artifact["id"]),
        artifact_sha256=artifact_hash,
        invocation_id=verified.invocation_id,
    )


def verify_codex_invocation_manifest(
    path: Path,
    *,
    invocation_id: str,
    snapshot_id: str,
) -> Mapping[str, Any]:
    """Verify schema bytes and identity links in the parent-owned invocation manifest."""

    value = json.loads(Path(path).read_text(encoding="utf-8"))
    required = {
        "invocation_manifest_version",
        "invocation_id",
        "selected_snapshot_id",
        "permission_profile",
        "permission_policy_sha256",
        "schema",
        "context_manifest",
        "final_output_path",
    }
    if not isinstance(value, Mapping) or set(value) != required:
        raise CodexSmokeEvidenceError("Codex invocation manifest fields are invalid")
    if value["invocation_manifest_version"] != 1:
        raise CodexSmokeEvidenceError("Codex invocation manifest version is unsupported")
    if value["invocation_id"] != invocation_id or value["selected_snapshot_id"] != snapshot_id:
        raise CodexSmokeEvidenceError("Codex invocation manifest identity does not match")
    for name in ("schema", "context_manifest"):
        reference = value[name]
        if not isinstance(reference, Mapping) or set(reference) != {"byte_count", "path", "sha256"}:
            raise CodexSmokeEvidenceError(f"Codex {name} reference is invalid")
        artifact_path = Path(reference["path"])
        data = artifact_path.read_bytes()
        if len(data) != reference["byte_count"] or sha256(data).hexdigest() != reference["sha256"]:
            raise CodexSmokeEvidenceError(f"Codex {name} bytes do not match the manifest")
    return value


def verify_codex_process_journal(
    path: Path,
    *,
    invocation_id: str,
    snapshot_id: str,
) -> Mapping[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise CodexSmokeEvidenceError("Codex process journal is malformed")
    result = value.get("result")
    if (
        value.get("control_plane_invocation_id") != invocation_id
        or value.get("selected_snapshot_id") != snapshot_id
        or not isinstance(result, Mapping)
        or result.get("run_id") != invocation_id
    ):
        raise CodexSmokeEvidenceError("Codex process journal identity does not match")
    if value.get("state") not in {"succeeded", "failed", "timed_out", "cancelled"}:
        raise CodexSmokeEvidenceError("Codex process journal is not terminal")
    return value


__all__ = [
    "CodexSmokeEvidenceError",
    "VerifiedSmokeSnapshot",
    "verify_codex_invocation_manifest",
    "verify_codex_process_journal",
    "verify_smoke_snapshot",
]
