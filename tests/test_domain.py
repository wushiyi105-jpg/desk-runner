import os
import tempfile
import unittest
from pathlib import Path

from app import domain
from app.store import Store

PAYLOAD = {
    "task": "产品周会纪要",
    "root": "meeting-notes",
    "filename": "weekly.md",
    "transcript": "讨论登录改版和埋点补齐。王敏负责埋点，周五前完成。",
    "requirements": "包含议题、结论、行动项。",
}

GENERATED = {
    "title": "产品周会纪要",
    "body": "## 议题\n- 登录改版\n- 埋点补齐\n\n## 结论\n本周完成埋点补齐。\n\n## 行动项\n- 会议时间：2026-12-07；主持人：张宁；记录：AI 助理。\n- 王敏：周五前完成埋点补齐。\n",
    "suggestions": [],
    "editable": True,
}

JUDGED = {
    "verdict": "usable",
    "risk": "low",
    "confidence": 0.9,
    "findings": [{"qid": "required", "finding": "三节齐全。"}],
    "missing": [],
    "next_action": "采用。",
}


class DeskRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DESK_ROOT"] = self.tmp.name
        self.store = Store(Path(self.tmp.name) / "app.db")

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("DESK_ROOT", None)

    def test_create_is_draft_and_writes_nothing(self):
        result = domain.create(PAYLOAD)
        self.assertEqual(result["status"], "draft")
        self.assertEqual(result["decision_source"], "none")
        self.assertFalse((Path(self.tmp.name) / "meeting-notes" / "weekly.md").exists())

    def test_root_escape_rejected(self):
        with self.assertRaises(ValueError):
            domain.create({**PAYLOAD, "root": "../escape"})
        with self.assertRaises(ValueError):
            domain.create({**PAYLOAD, "root": "."})

    def test_filename_escape_and_suffix_rejected(self):
        with self.assertRaises(ValueError):
            domain.create({**PAYLOAD, "filename": "../escape.md"})
        with self.assertRaises(ValueError):
            domain.create({**PAYLOAD, "filename": "notes.txt"})

    def test_model_generation_then_judge_then_write(self):
        created = domain.create(PAYLOAD)
        generated = domain.apply_generated(created, GENERATED, generated_by_model="synthetic")
        self.assertEqual(generated["status"], "generated")
        self.assertFalse((Path(self.tmp.name) / "meeting-notes" / "weekly.md").exists())
        reviewed = domain.apply_judge(generated, JUDGED, judged_by_model="synthetic")
        self.assertEqual(reviewed["status"], "reviewed")
        approved = domain.act({"result": reviewed}, "approve", {})
        self.assertEqual(approved["status"], "approved")
        saved = self.store.save(domain.KIND, PAYLOAD, approved)
        completed = domain.execute(self.store, saved)
        self.assertEqual(completed["result"]["status"], "completed")
        target = Path(self.tmp.name) / "meeting-notes" / "weekly.md"
        self.assertTrue(target.exists())
        self.assertEqual(completed["result"]["receipt"][0]["bytes"], target.stat().st_size)

    def test_rule_draft_cannot_be_approved(self):
        created = domain.create(PAYLOAD)
        with self.assertRaises(ValueError):
            domain.act({"result": created}, "approve", {})

    def test_generated_cannot_be_approved_without_judge(self):
        created = domain.create(PAYLOAD)
        generated = domain.apply_generated(created, GENERATED, generated_by_model="synthetic")
        with self.assertRaises(ValueError):
            domain.act({"result": generated}, "approve", {})

    def test_blocked_or_needs_work_cannot_be_approved(self):
        created = domain.create(PAYLOAD)
        generated = domain.apply_generated(created, GENERATED, generated_by_model="synthetic")
        blocked = domain.apply_judge(
            generated,
            {"verdict": "blocked", "risk": "high", "confidence": 0.8, "findings": [], "missing": [], "next_action": "停"},
            judged_by_model="synthetic",
        )
        self.assertEqual(blocked["status"], "blocked")
        with self.assertRaises(ValueError):
            domain.act({"result": blocked}, "approve", {})

    def test_tampered_content_cannot_be_written(self):
        created = domain.create(PAYLOAD)
        generated = domain.apply_generated(created, GENERATED, generated_by_model="synthetic")
        reviewed = domain.apply_judge(generated, JUDGED, judged_by_model="synthetic")
        approved = domain.act({"result": reviewed}, "approve", {})
        approved["draft_content"] += "\n篡改"
        with self.assertRaises(ValueError):
            domain.act({"result": approved}, "execute", {})

    def test_tool_result_and_scope(self):
        created = domain.create(PAYLOAD)
        record = {"id": "r1", "result": created}
        root = Path(self.tmp.name) / "meeting-notes"
        root.mkdir(parents=True)
        (root / "weekly.md").write_text("hello", encoding="utf-8")
        listed = domain.run_tool(record, "list_workspace", {})
        self.assertEqual(listed["count"], 1)
        read = domain.run_tool(record, "read_file", {"name": "weekly.md"})
        self.assertEqual(read["content"], "hello")
        inside = domain.run_tool(record, "check_scope", {"path": "weekly.md"})
        self.assertTrue(inside["inside"])
        outside = domain.run_tool(record, "check_scope", {"path": "../outside.md"})
        self.assertFalse(outside["inside"])

    def test_demo_writes_completed_receipt(self):
        completed = domain.demo()
        self.assertEqual(completed["completed"]["status"], "completed")
        self.assertTrue(Path(self.tmp.name, "demo", "product-weekly.md").exists())

