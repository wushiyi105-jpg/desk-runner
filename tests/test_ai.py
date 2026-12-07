import json
import unittest

from app import ai

BODY = (
    "## 议题\n- 登录改版\n- 埋点补齐\n\n## 结论\n本周完成埋点补齐，下周进入灰度。\n\n"
    "## 行动项\n- 会议时间：2026-12-07；主持人：张宁；记录：AI 助理。\n- 王敏：周五前完成埋点补齐。\n- 李哲：周五前提交灰度名单。\n"
)


class AITest(unittest.TestCase):
    def test_parse_generate(self):
        value = ai.parse_output(
            "generate",
            json.dumps({"title": "纪要", "body": BODY, "suggestions": [{"qid": "a", "suggestion": "补负责人"}], "editable": True}),
        )
        self.assertEqual(value["title"], "纪要")
        self.assertIn("## 行动项", value["body"])
        self.assertEqual(value["suggestions"][0]["qid"], "a")

    def test_parse_generate_code_fence(self):
        text = "```json\n" + json.dumps({"title": "t", "body": BODY, "suggestions": [], "editable": True}) + "\n```"
        self.assertEqual(ai.parse_output("generate", text)["title"], "t")

    def test_generate_too_short_rejected(self):
        with self.assertRaises(ai.AIError):
            ai.parse_output("generate", json.dumps({"title": "t", "body": "太短", "suggestions": [], "editable": True}))

    def test_parse_judge(self):
        value = ai.parse_output(
            "judge",
            json.dumps({"verdict": "usable", "risk": "low", "confidence": 1.5, "findings": [], "missing": [], "next_action": "采用"}),
        )
        self.assertEqual(value["confidence"], 1.0)
        self.assertEqual(value["verdict"], "usable")

    def test_parse_judge_rejects_bad_values(self):
        with self.assertRaises(ai.AIError):
            ai.parse_output("judge", json.dumps({"verdict": "ok", "risk": "low", "confidence": 0.5}))
        with self.assertRaises(ai.AIError):
            ai.parse_output("judge", json.dumps({"verdict": "usable", "risk": "low", "confidence": "x"}))

    def test_parse_explain(self):
        value = ai.parse_output("explain", json.dumps({"title": "依据", "body": "满足要求", "citations": ["原文"], "uncertainties": []}))
        self.assertEqual(value["citations"], ["原文"])

    def test_parse_observe_only_registered_tools(self):
        value = ai.parse_output("observe", json.dumps({"action": "list_workspace", "args": {}, "reason": "先列目录"}))
        self.assertEqual(value["action"], "list_workspace")
        with self.assertRaises(ai.AIError):
            ai.parse_output("observe", json.dumps({"action": "shell", "args": {}}))
        with self.assertRaises(ai.AIError):
            ai.parse_output("observe", json.dumps({"action": "finish", "args": []}))

    def test_messages_include_transcript_and_tools(self):
        item = {
            "id": "r1",
            "result": {
                "task": "t",
                "root": "meeting-notes",
                "filename": "a.md",
                "transcript": "会议原文",
                "requirements": "三节",
                "status": "draft",
                "draft_content": "",
            },
        }
        messages = ai._messages("generate", item, {}, [])
        self.assertEqual(messages[0]["role"], "system")
        payload = json.loads(messages[1]["content"])
        self.assertEqual(payload["context"]["transcript"], "会议原文")
        observe = json.loads(ai._messages("observe", item, {"branch": "cost"}, [])[1]["content"])
        self.assertEqual([tool["name"] for tool in observe["tools"]], ["list_workspace", "read_file", "check_scope", "finish"])
        self.assertEqual(observe["user_input"], {"branch": "cost"})

    def test_unknown_json_errors(self):
        with self.assertRaises(ai.AIError):
            ai.parse_output("generate", "not json")
        with self.assertRaises(ai.AIError):
            ai.parse_output("unknown", "{}")


if __name__ == "__main__":
    unittest.main()

