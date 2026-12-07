import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app import ai, domain
from app.store import BudgetError, ConflictError, Store

BODY = (
    "## 议题\n- 登录改版\n- 埋点补齐\n\n## 结论\n本周完成埋点补齐，下周进入灰度。\n\n"
    "## 行动项\n- 会议时间：2026-12-07；主持人：张宁；记录：AI 助理。\n- 王敏：周五前完成埋点补齐。\n- 李哲：周五前提交灰度名单。\n"
)
PAYLOAD = {
    "task": "产品周会纪要",
    "root": "meeting-notes",
    "filename": "weekly.md",
    "transcript": "讨论登录改版和埋点补齐。王敏负责埋点，周五前完成。",
    "requirements": "包含议题、结论、行动项。",
}


def model_result(content: dict) -> dict:
    return {
        "content": json.dumps(content, ensure_ascii=False),
        "requested_model": "synthetic-model",
        "actual_model": "synthetic-model",
        "latency_ms": 12,
        "input_tokens": 100,
        "output_tokens": 50,
    }


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DESK_ROOT"] = self.tmp.name
        self.store = Store(Path(self.tmp.name) / "app.db")
        self.store.save_settings(
            {
                "mode": "byok",
                "base_url": "http://127.0.0.1:9/v1",
                "model_name": "synthetic-model",
                "timeout_seconds": "5",
                "max_output_tokens": "900",
                "daily_limit": "50",
            },
            api_key="sk-test-secret",
        )

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("DESK_ROOT", None)

    def make_record(self) -> dict:
        return self.store.save(domain.KIND, PAYLOAD, domain.create(PAYLOAD))

    def test_key_is_encrypted_and_never_plaintext(self):
        with closing(sqlite3.connect(self.store.path)) as conn:
            values = dict(conn.execute("SELECT key, value FROM settings").fetchall())
        self.assertIn("api_key_enc", values)
        self.assertNotIn("sk-test-secret", json.dumps(values))
        self.assertTrue(self.store.settings()["has_key"])

    def test_versions_and_conflict(self):
        record = self.make_record()
        updated = self.store.update_result(record["id"], {**record["result"], "summary": "x"}, expected_version=record["version"])
        self.assertEqual(updated["version"], record["version"] + 1)
        with self.assertRaises(ConflictError):
            self.store.update_result(record["id"], record["result"], expected_version=record["version"])

    def test_generate_and_judge_writeback(self):
        record = self.make_record()
        pending = ai.preview(self.store, record, "generate")["pending"]
        with patch("app.ai.model.complete", return_value=model_result({"title": "纪要", "body": BODY, "suggestions": [], "editable": True})):
            run = ai.confirm(self.store, pending["id"], record)
        self.assertEqual(run["kind"], "run")
        record = self.store.get(record["id"])
        self.assertEqual(record["result"]["status"], "generated")
        self.assertTrue(record["result"]["draft_sha256"])

        pending = ai.preview(self.store, record, "judge")["pending"]
        judged = {"verdict": "usable", "risk": "low", "confidence": 0.9, "findings": [], "missing": [], "next_action": "采用"}
        with patch("app.ai.model.complete", return_value=model_result(judged)):
            run = ai.confirm(self.store, pending["id"], record)
        self.assertEqual(run["kind"], "run")
        record = self.store.get(record["id"])
        self.assertEqual(record["result"]["status"], "reviewed")
        self.assertEqual(record["result"]["judged_by_model"], "synthetic-model")

        approved = domain.act(record, "approve", {})
        self.store.update_result(record["id"], approved, expected_version=record["version"])
        approved_record = self.store.get(record["id"])
        completed = domain.act(approved_record, "execute", {})
        self.store.update_result(record["id"], completed, expected_version=approved_record["version"])
        self.assertTrue((Path(self.tmp.name) / "meeting-notes" / "weekly.md").exists())

    def test_config_drift_invalidates_pending(self):
        record = self.make_record()
        pending = ai.preview(self.store, record, "generate")["pending"]
        self.store.save_settings({**self.store.settings(), "model_name": "changed-model"})
        with self.assertRaises(ConflictError):
            ai.confirm(self.store, pending["id"], record)
        self.assertEqual(self.store.get_pending(pending["id"])["status"], "cancelled")

    def test_record_drift_invalidates_pending(self):
        record = self.make_record()
        pending = ai.preview(self.store, record, "generate")["pending"]
        updated = self.store.update_result(record["id"], {**record["result"], "summary": "changed"}, expected_version=record["version"])
        with self.assertRaises(ConflictError):
            ai.confirm(self.store, pending["id"], updated)
        self.assertEqual(self.store.get_pending(pending["id"])["status"], "cancelled")

    def test_daily_budget(self):
        self.store.save_settings({"daily_limit": "1"})
        first = self.make_record()
        second = self.make_record()
        p1 = ai.preview(self.store, first, "generate")["pending"]
        p2 = ai.preview(self.store, second, "generate")["pending"]
        self.store.claim_pending(p1["id"], 1)
        with self.assertRaises(BudgetError):
            self.store.claim_pending(p2["id"], 1)

    def test_observe_branch_is_bounded_and_records_tool_results(self):
        record = self.make_record()
        root = Path(self.tmp.name) / "meeting-notes"
        root.mkdir(parents=True)
        (root / "weekly.md").write_text("hello", encoding="utf-8")
        pending = ai.preview(self.store, record, "observe")["pending"]
        first = model_result({"action": "list_workspace", "args": {}, "reason": "先列目录"})
        second = model_result({"action": "finish", "args": {"note": "已核对"}, "reason": "结束"})
        with patch("app.ai.model.complete", side_effect=[first, second]):
            outcome = ai.confirm(self.store, pending["id"], record)
            self.assertEqual(outcome["kind"], "pending")
            self.assertEqual(outcome["tool"], "list_workspace")
            outcome = ai.confirm(self.store, outcome["pending"]["id"], record)
        self.assertEqual(outcome["kind"], "run")
        steps = outcome["run"]["output"]["steps"]
        self.assertEqual([step["tool"] for step in steps], ["list_workspace", "finish"])
        self.assertEqual(steps[0]["result"]["count"], 1)

    def test_old_database_is_migrated(self):
        path = Path(self.tmp.name) / "old.db"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(
                "CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT, payload TEXT, result TEXT, created_at TEXT)"
            )
            conn.execute(
                "INSERT INTO records VALUES ('old1','desk_task','{}','{\"status\":\"draft\"}','2026-01-01T00:00:00+00:00')"
            )
            conn.commit()
        store = Store(path)
        record = store.get("old1")
        self.assertEqual(record["version"], 1)
        self.assertTrue(record["updated_at"])


if __name__ == "__main__":
    unittest.main()

