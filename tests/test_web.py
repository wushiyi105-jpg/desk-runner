import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from app import server

BODY = (
    "## 议题\n- 登录改版\n- 埋点补齐\n\n## 结论\n本周完成埋点补齐，下周进入灰度。\n\n"
    "## 行动项\n- 会议时间：2026-12-07；主持人：张宁；记录：AI 助理。\n- 王敏：周五前完成埋点补齐。\n- 李哲：周五前提交灰度名单。\n"
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url: str, form: dict | None = None) -> tuple[int, str, dict]:
    data = urllib.parse.urlencode(form).encode("utf-8") if form is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if form is not None else "GET")
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=10) as response:
            return response.status, response.read().decode("utf-8", "replace"), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace"), dict(exc.headers)


class WebTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DESK_ROOT"] = self.tmp.name
        self.httpd = server.make_server(port=0, db=str(Path(self.tmp.name) / "app.db"))
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()
        os.environ.pop("DESK_ROOT", None)

    def test_pages_and_health(self):
        for path in ("/", "/app", "/app/tasks", "/app/tasks/new", "/app/ai", "/app/settings/ai", "/help"):
            code, body, _ = request(self.base + path)
            self.assertEqual(code, 200, path)
            self.assertIn("Desk Runner", body)
        code, body, _ = request(self.base + "/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["version"], "0.3.1")

    def test_create_and_export(self):
        code, _, headers = request(
            self.base + "/app/tasks/new",
            {
                "task": "产品周会纪要",
                "root": "meeting-notes",
                "filename": "weekly.md",
                "transcript": "讨论登录改版和埋点补齐。王敏负责埋点，周五前完成。",
                "requirements": "包含议题、结论、行动项。",
            },
        )
        self.assertEqual(code, 303)
        location = headers["Location"]
        self.assertTrue(location.startswith("/app/tasks/"))
        record_id = location.rsplit("/", 1)[-1]
        code, body, _ = request(self.base + location)
        self.assertEqual(code, 200)
        self.assertIn("产品周会纪要", body)
        self.assertIn("待模型生成", body)
        code, body, _ = request(self.base + f"/app/tasks/{record_id}/export")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["record"]["result"]["status"], "draft")
        self.assertFalse(payload["boundary"]["model_request_sent"])
        self.assertFalse(payload["boundary"]["real_model_sent"])
        self.assertFalse(payload["boundary"]["key_material_included"])

    def test_invalid_create_and_missing_page(self):
        code, body, _ = request(self.base + "/app/tasks/new", {"task": "x", "root": "../x", "filename": "a.md", "transcript": "t"})
        self.assertEqual(code, 400)
        self.assertIn("路径越界", body)
        code, _, _ = request(self.base + "/app/tasks/aaaaaaaaaaaa")
        self.assertEqual(code, 404)

    def test_generate_preview_confirm_and_execute(self):
        code, _, headers = request(
            self.base + "/app/settings/ai",
            {
                "mode": "byok",
                "base_url": "http://127.0.0.1:9/v1",
                "model_name": "synthetic-model",
                "timeout_seconds": "5",
                "max_output_tokens": "900",
                "daily_limit": "50",
                "api_key": "sk-test",
            },
        )
        self.assertEqual(code, 303)
        code, _, headers = request(
            self.base + "/app/tasks/new",
            {
                "task": "产品周会纪要",
                "root": "meeting-notes",
                "filename": "weekly.md",
                "transcript": "讨论登录改版和埋点补齐。王敏负责埋点，周五前完成。",
                "requirements": "包含议题、结论、行动项。",
            },
        )
        record_id = headers["Location"].rsplit("/", 1)[-1]
        code, _, headers = request(self.base + f"/app/tasks/{record_id}/ai/generate", {"note": "生成"})
        self.assertEqual(code, 303)
        pending_location = headers["Location"]
        self.assertTrue(pending_location.startswith("/app/ai/pending/"))
        code, body, _ = request(self.base + pending_location)
        self.assertEqual(code, 200)
        self.assertIn("确认并发送", body)
        generated = {
            "content": json.dumps({"title": "纪要", "body": BODY, "suggestions": [], "editable": True}, ensure_ascii=False),
            "requested_model": "synthetic-model",
            "actual_model": "synthetic-model",
            "latency_ms": 10,
            "input_tokens": 10,
            "output_tokens": 10,
        }
        with patch("app.ai.model.complete", return_value=generated):
            code, _, headers = request(self.base + pending_location + "/confirm", {})
        self.assertEqual(code, 303)
        self.assertTrue(headers["Location"].startswith("/app/ai/runs/"))
        code, body, _ = request(self.base + f"/app/tasks/{record_id}")
        self.assertIn("待模型判断", body)
        self.assertIn("## 行动项", body)
        code, body, _ = request(self.base + f"/app/tasks/{record_id}/export")
        self.assertEqual(code, 200)
        first_boundary = json.loads(body)["boundary"]
        self.assertTrue(first_boundary["model_request_sent"])
        self.assertEqual(first_boundary["model_endpoint"]["host"], "127.0.0.1")
        self.assertEqual(first_boundary["real_model_sent"], "unknown")

        request(
            self.base + "/app/settings/ai",
            {
                "mode": "byok",
                "base_url": "http://localhost:9/v1",
                "model_name": "synthetic-model-2",
                "timeout_seconds": "5",
                "max_output_tokens": "900",
                "daily_limit": "50",
                "api_key": "sk-test-2",
            },
        )
        code, body, _ = request(self.base + f"/app/tasks/{record_id}/export")
        self.assertEqual(code, 200)
        second_boundary = json.loads(body)["boundary"]
        self.assertEqual(second_boundary["model_endpoint"]["host"], "127.0.0.1")
        self.assertNotEqual(second_boundary["requested_models"], ["synthetic-model-2"])
        self.assertTrue(second_boundary["model_request_sent"])
        self.assertEqual(second_boundary["real_model_sent"], "unknown")


if __name__ == "__main__":
    unittest.main()

