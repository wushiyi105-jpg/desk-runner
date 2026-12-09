"""DSR-R1 write-intent, concurrency and recovery tests."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from app import domain
from app.store import ConflictError, Store

BODY = (
    "## 议题\n- 登录改版\n- 埋点补齐\n\n## 结论\n本周完成埋点补齐，下周进入灰度。\n\n"
    "## 行动项\n- 会议时间：2026-12-07；主持人：张宁；记录：AI 助理。\n"
    "- 王敏：周五前完成埋点补齐。\n- 李哲：周五前提交灰度名单。\n"
)
PAYLOAD = {
    "task": "产品周会纪要",
    "root": "meeting-notes",
    "filename": "weekly.md",
    "transcript": "讨论登录改版和埋点补齐。王敏负责埋点，周五前完成。",
    "requirements": "包含议题、结论、行动项。",
}
JUDGED = {
    "verdict": "usable",
    "risk": "low",
    "confidence": 0.9,
    "findings": [{"qid": "required", "finding": "三节齐全。"}],
    "missing": [],
    "next_action": "采用。",
}


class ExecutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DESK_ROOT"] = self.tmp.name
        self.db_path = Path(self.tmp.name) / "app.db"
        self.store = Store(self.db_path)

    def tearDown(self):
        self.store = None
        self.tmp.cleanup()
        os.environ.pop("DESK_ROOT", None)

    def approved(self):
        created = domain.create(PAYLOAD)
        generated = domain.apply_generated(created, {"title": "纪要", "body": BODY}, generated_by_model="synthetic")
        reviewed = domain.apply_judge(generated, JUDGED, judged_by_model="synthetic")
        approved = domain.act({"result": reviewed}, "approve", {})
        return self.store.save(domain.KIND, PAYLOAD, approved)

    def test_claim_then_write_then_complete_and_duplicate_is_refused(self):
        record = self.approved()
        completed = domain.execute(self.store, record)
        self.assertEqual(completed["result"]["status"], "completed")
        target = Path(self.tmp.name) / "meeting-notes" / "weekly.md"
        self.assertTrue(target.is_file())
        receipt = completed["result"]["receipt"][0]
        intent = self.store.list_write_intents("committed")[0]
        self.assertEqual(receipt["write_id"], intent["id"])
        self.assertEqual(receipt["sha256"], intent["content_sha256"])
        before = target.read_bytes()
        with self.assertRaises(ValueError):
            domain.execute(self.store, self.store.get(record["id"]))
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(len(self.store.list_write_intents("pending")), 0)

    def test_archive_before_execute_never_writes(self):
        record = self.approved()
        archived = domain.act(record, "archive", {})
        self.store.update_result(record["id"], archived, expected_version=record["version"])
        with self.assertRaises(ConflictError):
            domain.execute(self.store, record)
        self.assertFalse((Path(self.tmp.name) / "meeting-notes" / "weekly.md").exists())

    def test_archive_after_write_claim_is_rejected(self):
        record = self.approved()
        intent = self.store.begin_execute(record, domain.prepare_execute(record))
        writing = self.store.get(record["id"])
        with self.assertRaises(ValueError):
            domain.act(writing, "archive", {})
        self.assertFalse((Path(self.tmp.name) / "meeting-notes" / "weekly.md").exists())
        self.store.fail_execute(intent["id"], "测试回滚")
        self.assertEqual(self.store.get(record["id"])["result"]["status"], "approved")

    def test_replace_failure_restores_file_and_allows_retry(self):
        record = self.approved()
        target = Path(self.tmp.name) / "meeting-notes" / "weekly.md"
        target.parent.mkdir(parents=True)
        target.write_text("旧纪要", encoding="utf-8")
        with (
            patch("app.domain.os.replace", side_effect=OSError("替换失败")),
            self.assertRaises(OSError),
        ):
            domain.execute(self.store, record)
        current = self.store.get(record["id"])
        self.assertEqual(current["result"]["status"], "approved")
        self.assertIn("替换失败", current["result"]["write_error"])
        self.assertEqual(target.read_text(encoding="utf-8"), "旧纪要")
        failed = self.store.list_write_intents("failed")
        self.assertEqual(len(failed), 1)
        self.assertFalse(list(target.parent.glob("*.tmp")))
        retried = domain.execute(self.store, current)
        self.assertEqual(retried["result"]["status"], "completed")

    def test_db_commit_failure_recovers_from_durable_intent(self):
        record = self.approved()
        with (
            patch.object(self.store, "complete_execute", side_effect=RuntimeError("提交失败")),
            self.assertRaises(ConflictError),
        ):
            domain.execute(self.store, record)
        pending = self.store.list_write_intents("pending")
        self.assertEqual(len(pending), 1)
        self.assertEqual(self.store.get(record["id"])["result"]["status"], "writing")
        target = Path(self.tmp.name) / "meeting-notes" / "weekly.md"
        self.assertEqual(target.read_text(encoding="utf-8"), BODY.rstrip())

        recovered_store = Store(self.db_path)
        recovered = recovered_store.get(record["id"])
        self.assertEqual(recovered["result"]["status"], "completed")
        self.assertEqual(recovered["result"]["write_recovery"]["recovered"], True)
        self.assertEqual(recovered["result"]["receipt"][0]["write_id"], pending[0]["id"])
        self.assertEqual(len(recovered_store.list_write_intents("committed")), 1)

    def test_recovery_completion_failure_then_retry_commits_once_and_releases_lock(self):
        record = self.approved()
        with (
            patch.object(self.store, "complete_execute", side_effect=RuntimeError("完成提交失败")),
            self.assertRaises(ConflictError),
        ):
            domain.execute(self.store, record)
        pending = self.store.list_write_intents("pending")
        self.assertEqual(len(pending), 1)
        intent_id = pending[0]["id"]
        target = Path(self.tmp.name) / "meeting-notes" / "weekly.md"
        self.assertEqual(target.read_text(encoding="utf-8"), BODY.rstrip())

        # The target already has the intended bytes, but recovery's own
        # completion commit fails once. Recovery state must still be durable.
        with patch.object(self.store, "complete_recovery", side_effect=RuntimeError("恢复提交失败")):
            domain.recover_executions(self.store)
        blocked = self.store.get(record["id"])
        self.assertEqual(blocked["result"]["status"], "recovery_required")
        pending = self.store.list_write_intents("pending")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["id"], intent_id)
        self.assertEqual(int(pending[0]["record_version"]), blocked["version"])
        self.assertEqual(target.read_text(encoding="utf-8"), BODY.rstrip())

        # A later start, with the fault gone, must finish exactly once.
        recovered_store = Store(self.db_path)
        recovered = domain.recover_executions(recovered_store)
        self.assertEqual(recovered, [intent_id])
        completed = recovered_store.get(record["id"])
        self.assertEqual(completed["result"]["status"], "completed")
        receipt = completed["result"]["receipt"][0]
        self.assertEqual(receipt["write_id"], intent_id)
        self.assertEqual(receipt["sha256"], pending[0]["content_sha256"])
        self.assertEqual(completed["result"]["write_recovery"]["recovered"], True)
        self.assertEqual(len(recovered_store.list_write_intents("pending")), 0)
        self.assertEqual(len(recovered_store.list_write_intents("committed")), 1)

        # Repeated recovery is a no-op, not a second completion.
        self.assertEqual(domain.recover_executions(recovered_store), [])
        self.assertEqual(recovered_store.get(record["id"])["result"]["status"], "completed")

        # The same-target pending lock is released only after the commit.
        next_record = self.approved()
        next_intent = recovered_store.begin_execute(next_record, domain.prepare_execute(next_record))
        self.assertEqual(len(recovered_store.list_write_intents("pending")), 1)
        recovered_store.fail_execute(next_intent["id"], "清理测试领取")

    def test_legacy_recovery_required_version_gap_is_repaired_once(self):
        record = self.approved()
        intent = self.store.begin_execute(record, domain.prepare_execute(record))
        target = Path(self.tmp.name) / "meeting-notes" / "weekly.md"
        target.parent.mkdir(parents=True)
        target.write_bytes(str(intent["content"]).encode("utf-8"))

        # Simulate the 0.3.1 persisted scene: recovery_required bumped the
        # record but left write_intents.record_version one step behind.
        with self.store._conn() as conn:
            row = conn.execute(
                "SELECT version, result FROM records WHERE id = ?", (record["id"],)
            ).fetchone()
            blocked = json.loads(row["result"])
            blocked["status"] = "recovery_required"
            blocked["write_intent"] = {
                "id": intent["id"],
                "state": "pending",
                "target": intent["target"],
            }
            conn.execute(
                "UPDATE records SET result = ?, version = version + 1, updated_at = 'legacy' WHERE id = ?",
                (json.dumps(blocked, ensure_ascii=False), record["id"]),
            )

        recovered = domain.recover_executions(self.store)
        self.assertEqual(recovered, [intent["id"]])
        completed = self.store.get(record["id"])
        self.assertEqual(completed["result"]["status"], "completed")
        self.assertEqual(len(self.store.list_write_intents("pending")), 0)
        committed = self.store.list_write_intents("committed")
        self.assertEqual(len(committed), 1)
        self.assertEqual(committed[0]["record_version"], completed["version"] - 1)

    def test_concurrent_execute_one_winner_and_one_conflict(self):
        record = self.approved()
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                results.append(domain.execute(self.store, record))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(len(results), 1, errors)
        self.assertEqual(len(errors), 1, errors)
        self.assertIsInstance(errors[0], (ConflictError, ValueError))
        completed = self.store.get(record["id"])
        self.assertEqual(completed["result"]["status"], "completed")
        self.assertEqual(len(self.store.list_write_intents("committed")), 1)
        self.assertEqual(len(self.store.list_write_intents("pending")), 0)
        self.assertTrue((Path(self.tmp.name) / "meeting-notes" / "weekly.md").is_file())

    def test_model_provenance_is_derived_not_hardcoded(self):
        loopback = domain.model_provenance(
            [
                {
                    "status": "succeeded",
                    "send_digest": "d",
                    "requested_model": "m",
                    "actual_model": "m",
                    "send_facts": {
                        "request_attempted": True,
                        "request_sent": True,
                        "response_received": True,
                        "model_call_succeeded": True,
                        "validation_succeeded": True,
                        "endpoint_host": "127.0.0.1",
                        "endpoint_scheme": "http",
                        "endpoint_source": "user_configured_byok",
                    },
                }
            ],
        )
        self.assertTrue(loopback["model_request_sent"])
        self.assertEqual(loopback["real_model_sent"], "unknown")
        self.assertTrue(loopback["model_endpoint"]["loopback_endpoint"])
        self.assertEqual(loopback["model_endpoint"]["synthetic_loopback"], "unknown")

        remote = domain.model_provenance(
            [
                {
                    "status": "succeeded",
                    "send_digest": "d",
                    "requested_model": "m",
                    "actual_model": "m",
                    "send_facts": {
                        "request_attempted": True,
                        "request_sent": True,
                        "response_received": True,
                        "model_call_succeeded": True,
                        "validation_succeeded": True,
                        "endpoint_host": "api.example.com",
                        "endpoint_source": "user_configured_byok",
                    },
                }
            ],
        )
        self.assertEqual(remote["real_model_sent"], "unknown")
        self.assertEqual(remote["model_endpoint"]["source"], "user_configured_byok")

        failed = domain.model_provenance(
            [
                {
                    "status": "failed",
                    "send_digest": "d",
                    "requested_model": "m",
                    "actual_model": "",
                    "send_facts": {
                        "request_attempted": True,
                        "request_sent": False,
                        "response_received": False,
                        "model_call_succeeded": False,
                        "validation_succeeded": False,
                    },
                }
            ],
        )
        self.assertTrue(failed["model_request_attempted"])
        self.assertTrue(failed["model_request_failed"])
        self.assertFalse(failed["model_request_sent"])

        empty = domain.model_provenance([])
        self.assertFalse(empty["model_request_sent"])
        self.assertFalse(empty["real_model_sent"])

    def test_provenance_keeps_run_endpoint_after_settings_change_and_send_fact(self):
        run = {
            "status": "failed",
            "send_digest": "d",
            "requested_model": "m",
            "actual_model": "",
            "send_facts": {
                "request_attempted": True,
                "request_sent": True,
                "response_received": True,
                "model_call_succeeded": True,
                "validation_succeeded": False,
                "endpoint_host": "provider.example.com",
                "endpoint_scheme": "https",
                "endpoint_port": 443,
                "endpoint_source": "user_configured_byok",
            },
        }
        changed = domain.model_provenance([run], {"base_url": "http://localhost:9/v1"})
        self.assertEqual(changed["model_endpoint"]["host"], "provider.example.com")
        self.assertTrue(changed["model_request_sent"])
        self.assertTrue(changed["model_request_succeeded"])
        self.assertFalse(changed["model_validation_succeeded"])
        self.assertEqual(changed["real_model_sent"], "unknown")
        self.assertEqual(changed["model_endpoint"]["synthetic_loopback"], "unknown")
        self.assertFalse(changed["model_endpoint"]["loopback_endpoint"])

    def test_recovery_failure_stays_recovery_required_and_retry_restores_bytes(self):
        record = self.approved()
        target = Path(self.tmp.name) / "meeting-notes" / "weekly.md"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"\xff\xfeold-bytes")
        intent = self.store.begin_execute(record, domain.prepare_execute(record))
        target.unlink()
        with patch("app.domain.os.replace", side_effect=OSError("恢复替换失败")):
            domain.recover_executions(self.store)
        blocked = self.store.get(record["id"])
        self.assertEqual(blocked["result"]["status"], "recovery_required")
        self.assertIn("恢复", blocked["result"]["write_error"])
        self.assertEqual(len(self.store.list_write_intents("pending")), 1)
        self.assertFalse(target.exists())
        self.assertEqual(blocked["result"]["write_intent"]["id"], intent["id"])

        recovered_store = Store(self.db_path)
        recovered = recovered_store.get(record["id"])
        self.assertEqual(recovered["result"]["status"], "approved")
        self.assertEqual(target.read_bytes(), b"\xff\xfeold-bytes")
        self.assertEqual(len(recovered_store.list_write_intents("pending")), 0)
        self.assertEqual(len(recovered_store.list_write_intents("failed")), 1)

    def test_recovery_conflict_preserves_third_party_content(self):
        record = self.approved()
        target = Path(self.tmp.name) / "meeting-notes" / "weekly.md"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old")
        self.store.begin_execute(record, domain.prepare_execute(record))
        target.write_bytes(b"third-party")
        domain.recover_executions(self.store)
        blocked = self.store.get(record["id"])
        self.assertEqual(blocked["result"]["status"], "recovery_required")
        self.assertEqual(target.read_bytes(), b"third-party")
        self.assertEqual(len(self.store.list_write_intents("pending")), 1)

    def test_two_records_same_target_only_one_pending(self):
        first = self.approved()
        payload = dict(PAYLOAD, task="另一份周会纪要")
        created = domain.create(payload)
        generated = domain.apply_generated(created, {"title": "另一份", "body": BODY}, generated_by_model="synthetic")
        reviewed = domain.apply_judge(generated, JUDGED, judged_by_model="synthetic")
        approved = domain.act({"result": reviewed}, "approve", {})
        second = self.store.save(domain.KIND, payload, approved)
        barrier = threading.Barrier(2)
        outcomes = []

        def claim(record):
            try:
                barrier.wait(timeout=5)
                outcomes.append(self.store.begin_execute(record, domain.prepare_execute(record)))
            except Exception as exc:  # noqa: BLE001
                outcomes.append(exc)

        threads = [threading.Thread(target=claim, args=(first,)), threading.Thread(target=claim, args=(second,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(sum(not isinstance(item, Exception) for item in outcomes), 1, outcomes)
        self.assertEqual(len(self.store.list_write_intents("pending")), 1)
        self.assertFalse((Path(self.tmp.name) / "meeting-notes" / "weekly.md").exists())


if __name__ == "__main__":
    unittest.main()
