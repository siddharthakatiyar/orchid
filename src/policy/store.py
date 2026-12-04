"""Durable policy records and their append-only journal, on the existing SQLite state store."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from state.store import StateStore, ValidationError, _json_from_db, _utc_now

from .model import ProjectPolicy, normalize_policy, parse_policy, policy_sha256


@dataclass(frozen=True)
class PolicyRecord:
    project_id: str
    version: int
    document: dict[str, Any]
    sha256: str
    updated_at: str
    updated_by: str

    @property
    def policy(self) -> ProjectPolicy:
        return parse_policy(self.document)

    def to_json(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id, "version": self.version, "policy": self.document,
            "sha256": self.sha256, "updated_at": self.updated_at, "updated_by": self.updated_by,
        }


def _record(row: sqlite3.Row) -> PolicyRecord:
    return PolicyRecord(
        row["project_id"], row["version"], _json_from_db(row["policy_json"]), row["policy_sha256"],
        row["updated_at"], row["updated_by"],
    )


class PolicyStore:
    """Every write is one ``BEGIN IMMEDIATE`` transaction that updates the record and appends the journal."""

    def __init__(self, store: StateStore) -> None:
        self.store = store

    def get(self, project_id: str) -> PolicyRecord | None:
        conn = self.store._connect()
        try:
            row = conn.execute("SELECT * FROM project_policies WHERE project_id = ?", (project_id,)).fetchone()
            return _record(row) if row is not None else None
        finally:
            conn.close()

    def list(self) -> list[PolicyRecord]:
        conn = self.store._connect()
        try:
            return [_record(row) for row in conn.execute("SELECT * FROM project_policies ORDER BY project_id")]
        finally:
            conn.close()

    def history(self, project_id: str | None = None) -> list[dict[str, Any]]:
        conn = self.store._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM policy_journal" + (" WHERE project_id = ?" if project_id else "") + " ORDER BY sequence",
                (project_id,) if project_id else (),
            )
            return [
                {
                    "sequence": row["sequence"], "project_id": row["project_id"], "action": row["action"],
                    "actor": row["actor"], "reason": row["reason"], "created_at": row["created_at"],
                    "before": _json_from_db(row["before_json"]) if row["before_json"] else None,
                    "before_sha256": row["before_sha256"],
                    "after": _json_from_db(row["after_json"]) if row["after_json"] else None,
                    "after_sha256": row["after_sha256"],
                }
                for row in rows
            ]
        finally:
            conn.close()

    def set(self, project_id: str, document: Mapping[str, Any], *, actor: str, reason: str | None = None) -> PolicyRecord:
        """Validate, store and journal a policy. Setting an identical document is a no-op (no journal row)."""

        self._check(project_id, actor, reason)
        normalized = normalize_policy(document)
        digest = policy_sha256(normalized)

        def operation(conn: sqlite3.Connection) -> PolicyRecord:
            before = conn.execute("SELECT * FROM project_policies WHERE project_id = ?", (project_id,)).fetchone()
            if before is not None and before["policy_sha256"] == digest:
                return _record(before)
            now = _utc_now()
            version = (before["version"] + 1) if before is not None else 1
            conn.execute(
                "INSERT INTO project_policies(project_id, version, policy_json, policy_sha256, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(project_id) DO UPDATE SET version = excluded.version, "
                "policy_json = excluded.policy_json, policy_sha256 = excluded.policy_sha256, "
                "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                (project_id, version, json.dumps(normalized, sort_keys=True), digest, now, actor),
            )
            self._journal(conn, project_id, "set", actor, reason, before, json.dumps(normalized, sort_keys=True), digest, now)
            return _record(conn.execute("SELECT * FROM project_policies WHERE project_id = ?", (project_id,)).fetchone())

        return self.store._write(operation)

    def clear(self, project_id: str, *, actor: str, reason: str | None = None) -> bool:
        """Remove the standing policy (back to per-call grants). Returns whether one existed."""

        self._check(project_id, actor, reason)

        def operation(conn: sqlite3.Connection) -> bool:
            before = conn.execute("SELECT * FROM project_policies WHERE project_id = ?", (project_id,)).fetchone()
            if before is None:
                return False
            conn.execute("DELETE FROM project_policies WHERE project_id = ?", (project_id,))
            self._journal(conn, project_id, "clear", actor, reason, before, None, None, _utc_now())
            return True

        return self.store._write(operation)

    @staticmethod
    def _journal(conn, project_id, action, actor, reason, before, after_json, after_sha, now) -> None:
        conn.execute(
            "INSERT INTO policy_journal(project_id, action, actor, reason, before_json, before_sha256, "
            "after_json, after_sha256, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, action, actor, reason,
             before["policy_json"] if before is not None else None,
             before["policy_sha256"] if before is not None else None,
             after_json, after_sha, now),
        )

    @staticmethod
    def _check(project_id: str, actor: str, reason: str | None) -> None:
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValidationError("project id must be a non-empty string")
        if not isinstance(actor, str) or not actor.strip():
            raise ValidationError("actor must be a non-empty string")
        if reason is not None and not reason.strip():
            raise ValidationError("reason must be non-empty when provided")
