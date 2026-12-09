"""SQLite persistence with versioned records, BYOK settings and AI runs."""

from __future__ import annotations

import binascii
import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag

from . import domain, security

LATEST = 5
SETTING_KEYS = {
    "mode",
    "base_url",
    "model_name",
    "timeout_seconds",
    "max_output_tokens",
    "daily_limit",
}
DEFAULTS = {
    "mode": "local",
    "base_url": "https://api.openai.com/v1",
    "model_name": "gpt-4o-mini",
    "timeout_seconds": "20",
    "max_output_tokens": "900",
    "daily_limit": "50",
}


class ConflictError(RuntimeError):
    pass


class BudgetError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


class Store:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.environ.get("APP_DB", "data/app.db"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.key_path = self.path.parent / ".desk-runner-key"
        self._init()
        domain.recover_executions(self)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init(self) -> None:
        with self._conn() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            applied = {int(row[0]) for row in conn.execute("SELECT version FROM schema_migrations").fetchall()}
            if 1 not in applied:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS records (
                        id TEXT PRIMARY KEY,
                        kind TEXT NOT NULL,
                        payload TEXT NOT NULL,
                        result TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        version INTEGER NOT NULL DEFAULT 1
                    );
                    CREATE TABLE IF NOT EXISTS settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES ('settings_generation','0',?)",
                    (_now(),),
                )
                conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (1, ?)", (_now(),))
            if 2 not in applied:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS ai_runs (
                        id TEXT PRIMARY KEY,
                        pending_id TEXT,
                        record_id TEXT NOT NULL,
                        capability TEXT NOT NULL,
                        status TEXT NOT NULL,
                        model TEXT NOT NULL,
                        requested_model TEXT NOT NULL,
                        actual_model TEXT NOT NULL,
                        used_fallback INTEGER NOT NULL DEFAULT 0,
                        latency_ms INTEGER NOT NULL DEFAULT 0,
                        input_tokens INTEGER NOT NULL DEFAULT 0,
                        output_tokens INTEGER NOT NULL DEFAULT 0,
                        input_digest TEXT NOT NULL,
                        config_digest TEXT NOT NULL,
                        send_digest TEXT NOT NULL,
                        send_facts TEXT NOT NULL DEFAULT '{}',
                        output TEXT NOT NULL,
                        error TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS ai_pending (
                        id TEXT PRIMARY KEY,
                        record_id TEXT NOT NULL,
                        capability TEXT NOT NULL,
                        status TEXT NOT NULL,
                        request TEXT NOT NULL,
                        preview TEXT NOT NULL,
                        send_digest TEXT NOT NULL,
                        config_digest TEXT NOT NULL,
                        record_version INTEGER NOT NULL,
                        step INTEGER NOT NULL DEFAULT 0,
                        tool_history TEXT NOT NULL,
                        claim_token TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        attempted_at TEXT NOT NULL DEFAULT '',
                        next_pending_id TEXT NOT NULL DEFAULT '',
                        result TEXT NOT NULL DEFAULT '',
                        error TEXT NOT NULL DEFAULT ''
                    );
                    """
                )
                conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (2, ?)", (_now(),))
            if 3 not in applied:
                self._ensure_column(conn, "records", "updated_at", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "records", "version", "INTEGER NOT NULL DEFAULT 1")
                for table, columns in {
                    "ai_runs": [
                        ("pending_id", "TEXT"),
                        ("requested_model", "TEXT NOT NULL DEFAULT ''"),
                        ("actual_model", "TEXT NOT NULL DEFAULT ''"),
                        ("used_fallback", "INTEGER NOT NULL DEFAULT 0"),
                        ("config_digest", "TEXT NOT NULL DEFAULT ''"),
                        ("send_digest", "TEXT NOT NULL DEFAULT ''"),
                        ("error", "TEXT NOT NULL DEFAULT ''"),
                    ],
                    "ai_pending": [
                        ("record_version", "INTEGER NOT NULL DEFAULT 1"),
                        ("tool_history", "TEXT NOT NULL DEFAULT '[]'"),
                        ("claim_token", "TEXT NOT NULL DEFAULT ''"),
                        ("attempted_at", "TEXT NOT NULL DEFAULT ''"),
                        ("next_pending_id", "TEXT NOT NULL DEFAULT ''"),
                        ("result", "TEXT NOT NULL DEFAULT ''"),
                        ("error", "TEXT NOT NULL DEFAULT ''"),
                    ],
                }.items():
                    for column, definition in columns:
                        self._ensure_column(conn, table, column, definition)
                for index in (
                    "CREATE INDEX IF NOT EXISTS idx_records_created ON records(created_at)",
                    "CREATE INDEX IF NOT EXISTS idx_ai_runs_record ON ai_runs(record_id, created_at)",
                    "CREATE INDEX IF NOT EXISTS idx_ai_pending_status ON ai_pending(status, created_at)",
                ):
                    conn.execute(index)
                conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (3, ?)", (_now(),))
            if 4 not in applied:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS write_intents (
                        id TEXT PRIMARY KEY,
                        record_id TEXT NOT NULL,
                        record_version INTEGER NOT NULL,
                        target TEXT NOT NULL,
                        target_key TEXT NOT NULL DEFAULT '',
                        content TEXT NOT NULL,
                        content_sha256 TEXT NOT NULL,
                        previous_exists INTEGER NOT NULL DEFAULT 0,
                        previous_content TEXT NOT NULL DEFAULT '',
                        previous_blob BLOB,
                        previous_sha256 TEXT NOT NULL DEFAULT '',
                        record_snapshot TEXT NOT NULL,
                        state TEXT NOT NULL,
                        error TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_write_intents_pending_record
                        ON write_intents(record_id) WHERE state = 'pending';
                    """
                )
                conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (4, ?)", (_now(),))
            if 5 not in applied:
                self._ensure_column(conn, "write_intents", "target_key", "TEXT NOT NULL DEFAULT ''")
                self._ensure_column(conn, "write_intents", "previous_blob", "BLOB")
                self._ensure_column(conn, "ai_runs", "send_facts", "TEXT NOT NULL DEFAULT '{}'")
                for row in conn.execute("SELECT id, target FROM write_intents WHERE target_key = ''").fetchall():
                    conn.execute(
                        "UPDATE write_intents SET target_key = ? WHERE id = ?",
                        (domain.target_key(row["target"]), row["id"]),
                    )
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_write_intents_pending_target "
                    "ON write_intents(target_key) WHERE state = 'pending'"
                )
                conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (5, ?)", (_now(),))
            conn.execute("UPDATE records SET updated_at = COALESCE(NULLIF(updated_at,''), created_at)")

    @staticmethod
    def _ensure_column(conn, table: str, column: str, definition: str) -> None:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def save(self, kind: str, payload: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
        rid = uuid.uuid4().hex[:12]
        now = _now()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO records (id, kind, payload, result, created_at, updated_at, version) "
                "VALUES (?, ?, ?, ?, ?, ?, 1)",
                (rid, kind, _json(payload), _json(result), now, now),
            )
        return self.get(rid)

    def update_result(self, rid: str, result: dict[str, Any], expected_version: int | None = None) -> dict[str, Any]:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT version FROM records WHERE id = ?", (rid,)).fetchone()
            if not row:
                raise ValueError("记录不存在")
            version = int(row["version"])
            if expected_version is not None and version != expected_version:
                raise ConflictError("记录版本已变化，请刷新后重试")
            conn.execute(
                "UPDATE records SET result = ?, version = version + 1, updated_at = ? WHERE id = ?",
                (_json(result), _now(), rid),
            )
            conn.execute("COMMIT")
        return self.get(rid)

    def begin_execute(
        self,
        record: dict[str, Any],
        plan: dict[str, Any],
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Claim the write before touching the filesystem.

        The record moves to ``writing`` in the same transaction that stores the
        unique intent. A second execute, or an archive that already moved the
        version, therefore cannot reach the file write.
        """
        expected = int(record["version"] if expected_version is None else expected_version)
        if hashlib.sha256(str(plan["content"]).encode("utf-8")).hexdigest() != plan["content_sha256"]:
            raise ValueError("写入内容摘要不一致")
        if not str(plan["target"]).strip():
            raise ValueError("写入目标不能为空")
        intent_id = uuid.uuid4().hex[:12]
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT version, result FROM records WHERE id = ?", (record["id"],)).fetchone()
            if not row:
                raise ValueError("记录不存在")
            version = int(row["version"])
            if version != expected:
                raise ConflictError("记录版本已变化，请刷新后重试")
            current = json.loads(row["result"])
            if current.get("status") != "approved":
                raise ValueError("只有已采用且未被其他写入领取的任务才能写入")
            active = conn.execute(
                "SELECT id FROM write_intents WHERE record_id = ? AND state = 'pending'",
                (record["id"],),
            ).fetchone()
            if active:
                raise ConflictError("该任务已有未完成的写入，请先恢复或等待完成")
            key = domain.target_key(str(plan["target"]))
            target_active = conn.execute(
                "SELECT id FROM write_intents WHERE target_key = ? AND state = 'pending'",
                (key,),
            ).fetchone()
            if target_active:
                raise ConflictError("目标文件已有未完成的写入，请先恢复或等待完成")
            claim_result = dict(current)
            claim_result["status"] = "writing"
            claim_result["write_intent"] = {
                "id": intent_id,
                "state": "pending",
                "target": str(plan["target"]),
                "content_sha256": plan["content_sha256"],
            }
            claim_result["summary"] = f"{current.get('task', '')}: 正在写入，等待落盘确认"
            previous_blob = plan.get("previous_bytes")
            if previous_blob is None and plan.get("previous_exists"):
                previous_blob = str(plan.get("previous_content", "")).encode("utf-8")
            conn.execute(
                "INSERT INTO write_intents "
                "(id, record_id, record_version, target, target_key, content, content_sha256, previous_exists, "
                "previous_content, previous_blob, previous_sha256, record_snapshot, state, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (
                    intent_id,
                    record["id"],
                    version + 1,
                    str(plan["target"]),
                    key,
                    str(plan["content"]),
                    plan["content_sha256"],
                    int(bool(plan.get("previous_exists"))),
                    str(plan.get("previous_content", "")),
                    previous_blob,
                    str(plan.get("previous_sha256", "")),
                    _json(current),
                    now,
                    now,
                ),
            )
            conn.execute(
                "UPDATE records SET result = ?, version = version + 1, updated_at = ? WHERE id = ?",
                (_json(claim_result), now, record["id"]),
            )
            conn.execute("COMMIT")
        return self.get_write_intent(intent_id)

    def complete_execute(self, intent_id: str, result: dict[str, Any]) -> dict[str, Any]:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            intent = conn.execute("SELECT * FROM write_intents WHERE id = ?", (intent_id,)).fetchone()
            if not intent:
                raise ValueError("写入意图不存在")
            if intent["state"] == "committed":
                conn.execute("COMMIT")
                return self.get(intent["record_id"])
            if intent["state"] != "pending":
                raise ConflictError("写入意图已结束，不能重复完成")
            row = conn.execute(
                "SELECT version, result FROM records WHERE id = ?", (intent["record_id"],)
            ).fetchone()
            if not row:
                raise ConflictError("记录不存在")
            current = json.loads(row["result"])
            if (
                int(row["version"]) != int(intent["record_version"])
                or current.get("status") != "writing"
                or (current.get("write_intent") or {}).get("id") != intent_id
            ):
                raise ConflictError("记录已变化，不能完成这次写入")
            conn.execute(
                "UPDATE records SET result = ?, version = version + 1, updated_at = ? WHERE id = ?",
                (_json(result), _now(), intent["record_id"]),
            )
            conn.execute(
                "UPDATE write_intents SET state = 'committed', updated_at = ? WHERE id = ?",
                (_now(), intent_id),
            )
            conn.execute("COMMIT")
        return self.get(intent["record_id"])

    def complete_recovery(self, intent_id: str, result: dict[str, Any]) -> dict[str, Any]:
        """Commit a recovery whose target already has the intended bytes.

        Recovery can start from ``writing`` when the original completion failed
        without changing the record state, or from ``recovery_required`` after
        a failed restore/completion preserved the scene. ``complete_recovery``
        accepts both, but keeps the write-intent ownership and safe version
        checks. A retry after a transient completion failure therefore finds
        the same version and can commit once; a later retry sees ``committed``
        and is idempotent.
        """
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            intent = conn.execute("SELECT * FROM write_intents WHERE id = ?", (intent_id,)).fetchone()
            if not intent:
                raise ValueError("写入意图不存在")
            if intent["state"] == "committed":
                conn.execute("COMMIT")
                return self.get(intent["record_id"])
            if intent["state"] != "pending":
                raise ConflictError("写入意图已结束，不能重复完成")
            row = conn.execute(
                "SELECT version, result FROM records WHERE id = ?", (intent["record_id"],)
            ).fetchone()
            if not row:
                raise ConflictError("记录不存在")
            current = json.loads(row["result"])
            status = current.get("status")
            if status not in {"writing", "recovery_required"} or (
                current.get("write_intent") or {}
            ).get("id") != intent_id:
                raise ConflictError("记录已变化，不能完成这次恢复")
            record_version = int(row["version"])
            intent_version = int(intent["record_version"])
            if status == "recovery_required" and record_version == intent_version + 1:
                # 0.3.1 incremented the record without moving the durable
                # intent version. Repair only this one-step recovery gap in
                # the same transaction; wider drift still fails closed.
                conn.execute(
                    "UPDATE write_intents SET record_version = ? WHERE id = ?",
                    (record_version, intent_id),
                )
            elif record_version != intent_version:
                raise ConflictError("记录已变化，不能完成这次恢复")
            receipt = result.get("receipt") or []
            if (
                result.get("status") != "completed"
                or (result.get("write_intent") or {}).get("id") != intent_id
                or not receipt
                or receipt[0].get("sha256") != intent["content_sha256"]
            ):
                raise ConflictError("恢复结果与写入意图不一致")
            conn.execute(
                "UPDATE records SET result = ?, version = version + 1, updated_at = ? WHERE id = ?",
                (_json(result), _now(), intent["record_id"]),
            )
            conn.execute(
                "UPDATE write_intents SET state = 'committed', updated_at = ? WHERE id = ?",
                (_now(), intent_id),
            )
            conn.execute("COMMIT")
        return self.get(intent["record_id"])

    def fail_execute(
        self,
        intent_id: str,
        error: str,
        fallback_result: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            intent = conn.execute("SELECT * FROM write_intents WHERE id = ?", (intent_id,)).fetchone()
            if not intent:
                raise ValueError("写入意图不存在")
            if intent["state"] != "pending":
                conn.execute("COMMIT")
                return self.get(intent["record_id"])
            conn.execute(
                "UPDATE write_intents SET state = 'failed', error = ?, updated_at = ? WHERE id = ?",
                (str(error)[:2000], _now(), intent_id),
            )
            row = conn.execute(
                "SELECT version, result FROM records WHERE id = ?", (intent["record_id"],)
            ).fetchone()
            if row:
                current = json.loads(row["result"])
                claim = current.get("write_intent") or {}
                if claim.get("id") == intent_id and current.get("status") in {"writing", "recovery_required"}:
                    fallback = dict(fallback_result or json.loads(intent["record_snapshot"]))
                    fallback["status"] = "approved"
                    fallback["write_error"] = str(error)[:1000]
                    fallback["write_intent"] = {"id": intent_id, "state": "failed"}
                    fallback["summary"] = f"{fallback.get('task', '')}: 写入失败，已回滚，可重试"
                    conn.execute(
                        "UPDATE records SET result = ?, version = version + 1, updated_at = ? WHERE id = ?",
                        (_json(fallback), _now(), intent["record_id"]),
                    )
            conn.execute("COMMIT")
        return self.get(intent["record_id"])

    def mark_recovery_required(self, intent_id: str, error: str) -> dict[str, Any] | None:
        """Keep the intent pending but stop presenting the task as safely rolled back."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            intent = conn.execute("SELECT * FROM write_intents WHERE id = ?", (intent_id,)).fetchone()
            if not intent:
                raise ValueError("写入意图不存在")
            if intent["state"] != "pending":
                conn.execute("COMMIT")
                return self.get(intent["record_id"])
            conn.execute(
                "UPDATE write_intents SET error = ?, updated_at = ? WHERE id = ?",
                (str(error)[:2000], _now(), intent_id),
            )
            row = conn.execute(
                "SELECT version, result FROM records WHERE id = ?", (intent["record_id"],)
            ).fetchone()
            if row:
                current = json.loads(row["result"])
                if (
                    int(row["version"]) == int(intent["record_version"])
                    and current.get("status") == "writing"
                    and (current.get("write_intent") or {}).get("id") == intent_id
                ):
                    blocked = dict(current)
                    blocked["status"] = "recovery_required"
                    blocked["write_error"] = str(error)[:1000]
                    blocked["write_intent"] = {
                        "id": intent_id,
                        "state": "pending",
                        "target": intent["target"],
                    }
                    blocked["summary"] = f"{current.get('task', '')}: 旧文件恢复失败或目标冲突，现场已保留，待重试恢复"
                    conn.execute(
                        "UPDATE records SET result = ?, version = version + 1, updated_at = ? WHERE id = ?",
                        (_json(blocked), _now(), intent["record_id"]),
                    )
                    # The record and its durable intent must move version together.
                    # Otherwise a legitimate recovery completion is forever
                    # rejected by the old version or by status != writing.
                    conn.execute(
                        "UPDATE write_intents SET record_version = record_version + 1 WHERE id = ?",
                        (intent_id,),
                    )
            conn.execute("COMMIT")
        return self.get(intent["record_id"])

    def get_write_intent(self, intent_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM write_intents WHERE id = ?", (intent_id,)).fetchone()
        return self._intent_row(row) if row else None

    def list_write_intents(self, state: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if state:
                rows = conn.execute(
                    "SELECT * FROM write_intents WHERE state = ? ORDER BY created_at", (state,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM write_intents ORDER BY created_at").fetchall()
        return [self._intent_row(row) for row in rows]

    @staticmethod
    def _intent_row(row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "record_id": row["record_id"],
            "record_version": int(row["record_version"]),
            "target": row["target"],
            "content": row["content"],
            "content_sha256": row["content_sha256"],
            "previous_exists": bool(row["previous_exists"]),
            "previous_content": row["previous_content"],
            "previous_sha256": row["previous_sha256"],
            "previous_bytes": (
                bytes(row["previous_blob"])
                if row["previous_blob"] is not None
                else str(row["previous_content"]).encode("utf-8")
            ),
            "previous_bytes_exact": row["previous_blob"] is not None,
            "record_snapshot": json.loads(row["record_snapshot"]),
            "state": row["state"],
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get(self, rid: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM records WHERE id = ?", (rid,)).fetchone()
        return self._row(row) if row else None

    def list(self, kind: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT * FROM records WHERE kind = ? ORDER BY created_at DESC", (kind,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM records ORDER BY created_at DESC").fetchall()
        return [self._row(row) for row in rows]

    def context_records(self, limit: int = 8) -> list[dict[str, Any]]:
        records = self.list(domain.KIND)[:limit]
        return [
            {
                "id": item["id"],
                "task": item["result"].get("task"),
                "root": item["result"].get("root"),
                "filename": item["result"].get("filename"),
                "status": item["result"].get("status"),
            }
            for item in records
        ]

    @staticmethod
    def _row(row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "kind": row["kind"],
            "payload": json.loads(row["payload"]),
            "result": json.loads(row["result"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "version": int(row["version"]),
        }

    def dashboard(self) -> dict[str, Any]:
        records = self.list(domain.KIND)
        counts: dict[str, int] = {}
        for item in records:
            status = str(item["result"].get("status", "unknown"))
            counts[status] = counts.get(status, 0) + 1
        return {
            "records": len(records),
            "counts": counts,
            "runs": self.run_counts(),
            "pending": self.pending_counts(),
        }

    def save_settings(self, values: dict[str, Any], api_key: str | None = None) -> None:
        clean = {str(k): str(v) for k, v in values.items() if k in SETTING_KEYS}
        now = _now()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for key, value in clean.items():
                conn.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                    (key, value, now),
                )
            if api_key is not None and api_key.strip():
                conn.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES ('api_key_enc', ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                    (security.encrypt_text(api_key.strip(), key_path=self.key_path), now),
                )
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES ('settings_generation','1',?) "
                "ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT), updated_at = excluded.updated_at",
                (now,),
            )
            conn.execute("COMMIT")

    def clear_api_key(self) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'api_key_enc'")
            conn.execute(
                "INSERT INTO settings (key, value, updated_at) VALUES ('settings_generation','1',?) "
                "ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT), updated_at = excluded.updated_at",
                (_now(),),
            )

    def settings(self) -> dict[str, Any]:
        with self._conn() as conn:
            rows = {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM settings")}
        values = dict(DEFAULTS)
        values.update({key: rows[key] for key in SETTING_KEYS if key in rows})
        values["generation"] = int(rows.get("settings_generation", "0"))
        encrypted = rows.get("api_key_enc", "")
        values["has_key"] = bool(encrypted)
        values["key_fingerprint"] = ""
        values["api_key"] = ""
        if encrypted:
            try:
                plain = security.decrypt_text(encrypted, key_path=self.key_path)
                values["api_key"] = plain
                values["key_fingerprint"] = security.fingerprint(plain)
                values["has_key"] = True
            except (InvalidTag, ValueError, TypeError, KeyError, IndexError, binascii.Error):
                values["has_key"] = False
        return values

    def config_digest(self) -> str:
        settings = self.settings()
        return domain.digest(
            {
                "mode": settings["mode"],
                "base_url": settings["base_url"],
                "model_name": settings["model_name"],
                "timeout_seconds": settings["timeout_seconds"],
                "max_output_tokens": settings["max_output_tokens"],
                "daily_limit": settings["daily_limit"],
                "generation": settings["generation"],
                "key_fingerprint": settings["key_fingerprint"],
            }
        )

    def create_pending(
        self,
        record: dict[str, Any],
        capability: str,
        request: dict[str, Any],
        preview: dict[str, Any],
        send_digest: str,
        config_digest: str,
        step: int,
        tool_history: list[dict[str, Any]],
    ) -> dict[str, Any]:
        pid = uuid.uuid4().hex[:12]
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO ai_pending "
                "(id, record_id, capability, status, request, preview, send_digest, config_digest, "
                "record_version, step, tool_history, created_at) VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pid,
                    record["id"],
                    capability,
                    _json(request),
                    _json(preview),
                    send_digest,
                    config_digest,
                    record["version"],
                    step,
                    _json(tool_history),
                    _now(),
                ),
            )
        return self.get_pending(pid)

    def get_pending(self, pid: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM ai_pending WHERE id = ?", (pid,)).fetchone()
        return self._pending_row(row) if row else None

    def list_pending(self, record_id: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if record_id:
                rows = conn.execute(
                    "SELECT * FROM ai_pending WHERE record_id = ? ORDER BY created_at DESC", (record_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM ai_pending ORDER BY created_at DESC").fetchall()
        return [self._pending_row(row) for row in rows]

    def _pending_row(self, row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "record_id": row["record_id"],
            "capability": row["capability"],
            "status": row["status"],
            "request": json.loads(row["request"]),
            "preview": json.loads(row["preview"]),
            "send_digest": row["send_digest"],
            "config_digest": row["config_digest"],
            "record_version": int(row["record_version"]),
            "step": int(row["step"]),
            "tool_history": json.loads(row["tool_history"]),
            "created_at": row["created_at"],
            "attempted_at": row["attempted_at"],
            "next_pending_id": row["next_pending_id"],
            "result": json.loads(row["result"]) if row["result"] else None,
            "error": row["error"],
        }

    def claim_pending(self, pid: str, daily_limit: int) -> dict[str, Any]:
        token = uuid.uuid4().hex
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_pending WHERE id = ?", (pid,)).fetchone()
            if not row:
                raise ValueError("待确认请求不存在")
            if row["status"] != "pending":
                raise ConflictError(f"待确认请求状态为 {row['status']}，不能重复确认")
            today = datetime.now(timezone.utc).date().isoformat()
            count = conn.execute(
                "SELECT COUNT(*) FROM ai_pending WHERE attempted_at LIKE ?", (today + "%",)
            ).fetchone()[0]
            if int(count) >= int(daily_limit):
                raise BudgetError("今日模型调用次数已达上限")
            conn.execute(
                "UPDATE ai_pending SET status = 'running', claim_token = ?, attempted_at = ? WHERE id = ?",
                (token, _now(), pid),
            )
            conn.execute("COMMIT")
        pending = self.get_pending(pid)
        pending["claim_token"] = token
        return pending

    def finish_pending(
        self,
        pending: dict[str, Any],
        output: dict[str, Any],
        *,
        model: str,
        latency_ms: int,
        input_tokens: int,
        output_tokens: int,
        input_data: dict[str, Any] | None = None,
        record_result: dict[str, Any] | None = None,
        requested_model: str = "",
        actual_model: str = "",
        send_facts: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        facts = send_facts if send_facts is not None else {
            "request_attempted": True,
            "request_sent": True,
            "response_received": True,
            "model_call_succeeded": True,
            "validation_succeeded": True,
        }
        run_id = uuid.uuid4().hex[:12]
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_pending WHERE id = ?", (pending["id"],)).fetchone()
            if not row:
                raise ValueError("待确认请求不存在")
            if row["status"] == "done":
                existing = conn.execute(
                    "SELECT * FROM ai_runs WHERE pending_id = ? ORDER BY created_at DESC LIMIT 1", (pending["id"],)
                ).fetchone()
                conn.execute("COMMIT")
                return self._run_row(existing)
            if row["status"] != "running" or row["claim_token"] != pending.get("claim_token"):
                raise ConflictError("待确认请求已被处理")
            conn.execute(
                "INSERT INTO ai_runs (id, pending_id, record_id, capability, status, model, requested_model, "
                "actual_model, used_fallback, latency_ms, input_tokens, output_tokens, input_digest, config_digest, "
                "send_digest, send_facts, output, error, created_at) "
                "VALUES (?, ?, ?, ?, 'succeeded', ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)",
                (
                    run_id,
                    pending["id"],
                    pending["record_id"],
                    pending["capability"],
                    model,
                    requested_model or model,
                    actual_model or model,
                    latency_ms,
                    input_tokens,
                    output_tokens,
                    domain.digest(input_data or pending["request"]),
                    row["config_digest"],
                    row["send_digest"],
                    _json(facts),
                    _json(output),
                    _now(),
                ),
            )
            conn.execute(
                "UPDATE ai_pending SET status = 'done', result = ? WHERE id = ?",
                (_json(output), pending["id"]),
            )
            if record_result is not None:
                record_row = conn.execute(
                    "SELECT version FROM records WHERE id = ?", (pending["record_id"],)
                ).fetchone()
                if not record_row or int(record_row["version"]) != int(row["record_version"]):
                    raise ConflictError("记录已变化，不能写回模型结果")
                conn.execute(
                    "UPDATE records SET result = ?, version = version + 1, updated_at = ? WHERE id = ?",
                    (_json(record_result), _now(), pending["record_id"]),
                )
            conn.execute("COMMIT")
        with self._conn() as conn:
            run = conn.execute("SELECT * FROM ai_runs WHERE id = ?", (run_id,)).fetchone()
        return self._run_row(run)

    def finish_pending_and_create_next(
        self,
        pending: dict[str, Any],
        *,
        current_output: dict[str, Any],
        next_request: dict[str, Any],
        next_preview: dict[str, Any],
        next_send_digest: str,
        next_config_digest: str,
        next_step: int,
        next_tool_history: list[dict[str, Any]],
        model: str,
        latency_ms: int,
        input_tokens: int,
        output_tokens: int,
        send_facts: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        facts = send_facts if send_facts is not None else {
            "request_attempted": True,
            "request_sent": True,
            "response_received": True,
            "model_call_succeeded": True,
            "validation_succeeded": True,
        }
        run_id = uuid.uuid4().hex[:12]
        next_id = uuid.uuid4().hex[:12]
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_pending WHERE id = ?", (pending["id"],)).fetchone()
            if not row or row["status"] != "running" or row["claim_token"] != pending.get("claim_token"):
                raise ConflictError("待确认请求已被处理")
            conn.execute(
                "INSERT INTO ai_runs (id, pending_id, record_id, capability, status, model, requested_model, "
                "actual_model, used_fallback, latency_ms, input_tokens, output_tokens, input_digest, config_digest, "
                "send_digest, send_facts, output, error, created_at) "
                "VALUES (?, ?, ?, ?, 'succeeded', ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, '', ?)",
                (
                    run_id,
                    pending["id"],
                    pending["record_id"],
                    pending["capability"],
                    model,
                    model,
                    model,
                    latency_ms,
                    input_tokens,
                    output_tokens,
                    domain.digest(pending["request"]),
                    row["config_digest"],
                    row["send_digest"],
                    _json(facts),
                    _json(current_output),
                    _now(),
                ),
            )
            conn.execute(
                "UPDATE ai_pending SET status = 'done', result = ?, next_pending_id = ? WHERE id = ?",
                (_json(current_output), next_id, pending["id"]),
            )
            conn.execute(
                "INSERT INTO ai_pending "
                "(id, record_id, capability, status, request, preview, send_digest, config_digest, "
                "record_version, step, tool_history, created_at) VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    next_id,
                    pending["record_id"],
                    pending["capability"],
                    _json(next_request),
                    _json(next_preview),
                    next_send_digest,
                    next_config_digest,
                    row["record_version"],
                    next_step,
                    _json(next_tool_history),
                    _now(),
                ),
            )
            conn.execute("COMMIT")
        with self._conn() as conn:
            run = conn.execute("SELECT * FROM ai_runs WHERE id = ?", (run_id,)).fetchone()
        return self._run_row(run), self.get_pending(next_id)

    def fail_pending(
        self,
        pid: str,
        error: str,
        claim_token: str = "",
        send_facts: dict[str, Any] | None = None,
    ) -> None:
        facts = send_facts if send_facts is not None else {
            "request_attempted": True,
            "request_sent": "unknown",
            "response_received": False,
            "model_call_succeeded": False,
            "validation_succeeded": False,
        }
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM ai_pending WHERE id = ?", (pid,)).fetchone()
            if not row:
                conn.execute("COMMIT")
                return
            if row["status"] in {"done", "failed"}:
                conn.execute("COMMIT")
                return
            if claim_token and row["claim_token"] != claim_token:
                conn.execute("COMMIT")
                return
            conn.execute(
                "UPDATE ai_pending SET status = 'failed', error = ? WHERE id = ?",
                (str(error)[:2000], pid),
            )
            request = json.loads(row["request"])
            conn.execute(
                "INSERT INTO ai_runs (id, pending_id, record_id, capability, status, model, requested_model, "
                "actual_model, used_fallback, latency_ms, input_tokens, output_tokens, input_digest, config_digest, "
                "send_digest, send_facts, output, error, created_at) "
                "VALUES (?, ?, ?, ?, 'failed', ?, ?, '', 0, 0, 0, 0, ?, ?, ?, ?, '{}', ?, ?)",
                (
                    uuid.uuid4().hex[:12],
                    pid,
                    row["record_id"],
                    row["capability"],
                    request.get("model", ""),
                    request.get("model", ""),
                    domain.digest(request),
                    row["config_digest"],
                    row["send_digest"],
                    _json(facts),
                    str(error)[:2000],
                    _now(),
                ),
            )
            conn.execute("COMMIT")

    def cancel_pending(self, pid: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE ai_pending SET status = 'cancelled' WHERE id = ? AND status = 'pending'", (pid,)
            )

    def list_runs(self, record_id: str | None = None) -> list[dict[str, Any]]:
        with self._conn() as conn:
            if record_id:
                rows = conn.execute(
                    "SELECT * FROM ai_runs WHERE record_id = ? ORDER BY created_at DESC", (record_id,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM ai_runs ORDER BY created_at DESC").fetchall()
        return [self._run_row(row) for row in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM ai_runs WHERE id = ?", (run_id,)).fetchone()
        return self._run_row(row) if row else None

    @staticmethod
    def _run_row(row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "pending_id": row["pending_id"],
            "record_id": row["record_id"],
            "capability": row["capability"],
            "status": row["status"],
            "model": row["model"],
            "requested_model": row["requested_model"],
            "actual_model": row["actual_model"],
            "used_fallback": bool(row["used_fallback"]),
            "latency_ms": int(row["latency_ms"]),
            "input_tokens": int(row["input_tokens"]),
            "output_tokens": int(row["output_tokens"]),
            "input_digest": row["input_digest"],
            "config_digest": row["config_digest"],
            "send_digest": row["send_digest"],
            "send_facts": json.loads(row["send_facts"]) if row["send_facts"] else {},
            "output": json.loads(row["output"]),
            "error": row["error"],
            "created_at": row["created_at"],
        }

    def run_counts(self) -> dict[str, int]:
        with self._conn() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS count FROM ai_runs GROUP BY status").fetchall()
        return {row["status"]: int(row["count"]) for row in rows}

    def pending_counts(self) -> dict[str, int]:
        with self._conn() as conn:
            rows = conn.execute("SELECT status, COUNT(*) AS count FROM ai_pending GROUP BY status").fetchall()
        return {row["status"]: int(row["count"]) for row in rows}
