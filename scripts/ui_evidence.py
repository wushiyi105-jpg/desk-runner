"""Capture deterministic Desk Runner evidence with a synthetic model endpoint.

The only outbound model calls go to a loopback OpenAI-compatible server owned by
this script. No real key, model, customer data or supplier endpoint is used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import sys
import tempfile
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import domain, server
from app.store import Store

SECRET = "sk-evidence-secret"
BODY = (
    "## 议题\n- 登录改版\n- 埋点补齐\n\n"
    "## 结论\n本周完成埋点补齐，下周进入灰度；灰度名单由产品确认。\n\n"
    "## 行动项\n- 王敏：周五前完成埋点补齐。\n- 李哲：周五前提交灰度名单。\n"
    "- 会议时间：2026-12-07；主持人：张宁；记录：AI 助理。\n"
)
TRANSCRIPT = "讨论登录改版、埋点补齐和下周灰度。王敏负责埋点，周五前完成；李哲负责灰度名单。"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()[:24]
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"not a PNG: {path}")
    return struct.unpack(">II", data[16:24])


class FakeModel:
    def __init__(self):
        self.calls = 0
        self.targets: list[str] = []
        self.hosts: list[str] = []
        self.key_seen = False
        self.observe_index: dict[str, int] = {}

    def response(self, messages: list[dict], model: str) -> dict | str:
        system = messages[0].get("content", "")
        user = json.loads(messages[1].get("content", "{}"))
        if "会议纪要撰写模型" in system:
            return {"title": "产品周会纪要", "body": BODY, "suggestions": [], "editable": True}
        if "纪要质量判断模型" in system:
            return {
                "verdict": "usable",
                "risk": "low",
                "confidence": 0.93,
                "findings": [{"qid": "required", "finding": "议题、结论、行动项齐全，行动项有负责人和截止时间。"}],
                "missing": [],
                "next_action": "采用并写入限定目录。",
            }
        if "解释模型" in system:
            return {
                "title": "纪要与原文对应关系",
                "body": "纪要中的议题、结论和行动项均能在会议原文中找到依据，没有新增负责人或日期。",
                "citations": ["原文：王敏负责埋点，周五前完成", "原文：李哲负责灰度名单"],
                "uncertainties": ["灰度日期尚未在原文中明确。"],
            }
        if "目录观察模型" in system:
            history = user.get("history") or []
            if not history:
                return {"action": "list_workspace", "args": {}, "reason": "先列限定目录"}
            if len(history) == 1:
                return {"action": "check_scope", "args": {"path": "../escape.md"}, "reason": "核对越界路径被拒绝"}
            return {"action": "finish", "args": {"note": "目录内文件已核对，越界路径被拒绝。"}, "reason": "结束观察"}
        return {"error": "unexpected capability"}


class ModelHandler(BaseHTTPRequestHandler):
    fake: FakeModel

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        self.fake.calls += 1
        self.fake.targets.append(self.path)
        self.fake.hosts.append(self.headers.get("Host", ""))
        self.fake.key_seen = self.fake.key_seen or (self.headers.get("Authorization") == f"Bearer {SECRET}")
        payload = json.loads(raw.decode("utf-8"))
        value = self.fake.response(payload["messages"], payload.get("model", ""))
        body = json.dumps(
            {
                "id": f"chatcmpl-{self.fake.calls}",
                "object": "chat.completion",
                "model": payload.get("model", "synthetic"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(value, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
            },
            ensure_ascii=False,
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="ui-evidence")
    args = parser.parse_args()
    out = Path(args.out).resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    tmp = Path(tempfile.mkdtemp(prefix="desk-runner-evidence-"))
    desk_root = tmp / "desk-root"
    desk_root.mkdir()
    os.environ["DESK_ROOT"] = str(desk_root)

    fake = FakeModel()
    handler = type("BoundModelHandler", (ModelHandler,), {"fake": fake})
    model_server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=model_server.serve_forever, daemon=True).start()
    model_url = f"http://127.0.0.1:{model_server.server_address[1]}/v1"

    db = str(tmp / "app.db")
    web = server.make_server(port=0, db=db)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{web.server_address[1]}"

    store = Store(db)
    store.save_settings(
        {
            "mode": "byok",
            "base_url": model_url,
            "model_name": "synthetic-minutes",
            "timeout_seconds": "20",
            "max_output_tokens": "900",
            "daily_limit": "50",
        },
        api_key=SECRET,
    )

    shots: list[str] = []
    manifest: dict = {
        "version": domain.VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "synthetic_model_calls": 0,
        "synthetic_http_targets": [],
        "real_model_sent": False,
        "key_leak": False,
        "synthetic_key_seen": False,
        "local_runs": 0,
        "byok_runs": 0,
        "horizontal_overflow": False,
    }

    def shot(page, name: str, path: str | None = None) -> None:
        if path:
            page.goto(base + path)
        page.wait_for_load_state("networkidle")
        target = out / name
        page.screenshot(path=str(target), full_page=True)
        shots.append(name)
        w, h = png_size(target)
        if w > 2000 or h > 20000:
            raise ValueError(f"suspicious screenshot size {name}: {w}x{h}")

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()

            shot(page, "01-landing.png", "/")
            shot(page, "02-workbench-empty.png", "/app")
            shot(page, "03-new-task.png", "/app/tasks/new")
            shot(page, "04-settings.png", "/app/settings/ai")
            shot(page, "05-help.png", "/help")

            # Scope rejection: absolute path and ../ must not create a task.
            page.goto(base + "/app/tasks/new")
            page.get_by_label("任务名称").fill("越界任务")
            page.get_by_label("限定子目录").fill("../escape")
            page.get_by_label("纪要文件名").fill("escape.md")
            page.get_by_label("会议原文 / 要点").fill(TRANSCRIPT)
            page.get_by_role("button", name="保存任务草稿").click()
            page.wait_for_load_state("networkidle")
            scope_status = page.evaluate("document.querySelector('h2')?.textContent || ''")
            scope_body = page.inner_text("body")
            shot(page, "06-scope-reject.png")
            manifest["scope_reject"] = {
                "root": "../escape",
                "heading": scope_status,
                "rejected": "路径越界" in scope_body or "请求未完成" in scope_body,
            }

            # Main flow: create -> generate -> judge -> approve -> execute.
            page.goto(base + "/app/tasks/new")
            page.get_by_label("任务名称").fill("产品周会纪要")
            page.get_by_label("限定子目录").fill("meeting-notes")
            page.get_by_label("纪要文件名").fill("2026-12-07-product-weekly.md")
            page.get_by_label("会议原文 / 要点").fill(TRANSCRIPT)
            page.get_by_role("button", name="保存任务草稿").click()
            page.wait_for_load_state("networkidle")
            record = store.list(domain.KIND)[0]
            rid = record["id"]
            shot(page, "07-task-draft.png", f"/app/tasks/{rid}")
            shot(page, "08-tasks-list.png", "/app/tasks")

            page.goto(base + f"/app/tasks/{rid}")
            page.get_by_role("button", name="生成纪要").click()
            page.wait_for_load_state("networkidle")
            shot(page, "09-generate-confirm.png")
            page.get_by_role("button", name="确认并发送").click()
            page.wait_for_load_state("networkidle")
            shot(page, "10-generate-run.png")
            generated = store.get(rid)
            manifest["generated_status"] = generated["result"]["status"]

            page.goto(base + f"/app/tasks/{rid}")
            page.get_by_role("button", name="判断纪要").click()
            page.wait_for_load_state("networkidle")
            shot(page, "11-judge-confirm.png")
            page.get_by_role("button", name="确认并发送").click()
            page.wait_for_load_state("networkidle")
            shot(page, "12-judge-run.png")
            judged = store.get(rid)
            manifest["judge_status"] = judged["result"]["status"]
            manifest["judge_verdict"] = judged["result"].get("review", {}).get("verdict")

            page.goto(base + f"/app/tasks/{rid}")
            shot(page, "13-task-reviewed.png")
            page.get_by_role("button", name="采用这份纪要").click()
            page.wait_for_load_state("networkidle")
            shot(page, "14-task-approved.png")
            page.get_by_role("button", name="写入限定目录").click()
            page.wait_for_load_state("networkidle")
            shot(page, "15-task-completed.png")
            completed = store.get(rid)
            manifest["completed_status"] = completed["result"]["status"]
            manifest["receipt"] = completed["result"]["receipt"]
            written = desk_root / "meeting-notes" / "2026-12-07-product-weekly.md"
            manifest["written_file"] = {
                "exists": written.is_file(),
                "bytes": written.stat().st_size if written.is_file() else 0,
                "sha256": sha256(written) if written.is_file() else "",
                "matches_receipt": written.is_file() and sha256(written) == completed["result"]["receipt"][0]["sha256"],
            }

            # Recovery failure keeps the intent pending and the original bytes intact.
            recovery_payload = {
                "task": "恢复失败任务",
                "root": "recovery",
                "filename": "recovery.md",
                "transcript": TRANSCRIPT,
                "requirements": "包含议题、结论、行动项。",
            }
            recovery_target = desk_root / "recovery" / "recovery.md"
            recovery_target.parent.mkdir(parents=True)
            recovery_target.write_bytes(b"\xff\xfeold-bytes")
            recovery_created = domain.create(recovery_payload)
            recovery_generated = domain.apply_generated(
                recovery_created,
                {"title": "恢复任务", "body": BODY, "suggestions": [], "editable": True},
                generated_by_model="synthetic-minutes",
            )
            recovery_reviewed = domain.apply_judge(
                recovery_generated,
                {
                    "verdict": "usable",
                    "risk": "low",
                    "confidence": 0.9,
                    "findings": [],
                    "missing": [],
                    "next_action": "采用。",
                },
                judged_by_model="synthetic-minutes",
            )
            recovery_approved = domain.act({"result": recovery_reviewed}, "approve", {})
            recovery_record = store.save(domain.KIND, recovery_payload, recovery_approved)
            intent = store.begin_execute(recovery_record, domain.prepare_execute(recovery_record))
            recovery_target.unlink()
            with patch("app.domain.os.replace", side_effect=OSError("恢复替换失败")):
                domain.recover_executions(store)
            blocked = store.get(recovery_record["id"])
            page.goto(base + f"/app/tasks/{recovery_record['id']}")
            shot(page, "24-recovery-required.png")
            manifest["recovery_failure"] = {
                "status": blocked["result"]["status"],
                "intent_state": store.get_write_intent(intent["id"])["state"],
                "target_exists": recovery_target.exists(),
                "write_error": blocked["result"].get("write_error", ""),
            }
            page.get_by_role("button", name="重试恢复旧文件").click()
            page.wait_for_load_state("networkidle")
            shot(page, "25-recovery-retried.png")
            retried = store.get(recovery_record["id"])
            manifest["recovery_retry"] = {
                "status": retried["result"]["status"],
                "target_bytes": recovery_target.read_bytes().hex() if recovery_target.is_file() else "",
                "pending_intents": len(store.list_write_intents("pending")),
            }

            # Export JSON and verify boundary declaration contains no secret.
            page.goto(base + f"/app/tasks/{rid}")
            with page.expect_download() as download_info:
                page.get_by_role("link", name="导出 JSON").click()
            download = download_info.value
            export_path = out / "export-task.json"
            download.save_as(str(export_path))
            export_text = export_path.read_text(encoding="utf-8")
            export = json.loads(export_text)
            manifest["export"] = {
                "boundary": export.get("boundary"),
                "key_material_included": "sk-evidence-secret" in export_text,
                "run_count": len(export.get("runs", [])),
            }
            manifest["key_leak"] = manifest["key_leak"] or ("sk-evidence-secret" in export_text)

            # Explain capability on the completed task.
            page.goto(base + f"/app/tasks/{rid}")
            page.get_by_role("button", name="解释依据").click()
            page.wait_for_load_state("networkidle")
            page.get_by_role("button", name="确认并发送").click()
            page.wait_for_load_state("networkidle")
            shot(page, "16-explain-run.png")

            # Observe: three bounded confirmations, ending with finish.
            page.goto(base + f"/app/tasks/{rid}")
            page.get_by_role("button", name="观察目录").click()
            page.wait_for_load_state("networkidle")
            observe_steps = 0
            while "/app/ai/pending/" in page.url and observe_steps < 4:
                observe_steps += 1
                shot(page, f"17-observe-confirm-{observe_steps}.png")
                page.get_by_role("button", name="确认并发送").click()
                page.wait_for_load_state("networkidle")
            shot(page, "18-observe-run.png")
            runs = store.list_runs(rid)
            observe_run = next(run for run in runs if run["capability"] == "observe")
            manifest["observe"] = {
                "confirmations": observe_steps,
                "tools": [step["tool"] for step in observe_run["output"]["steps"]],
                "tool_results": [
                    {"tool": step["tool"], "keys": sorted(step["result"].keys())}
                    for step in observe_run["output"]["steps"]
                ],
                "check_scope_inside": next(
                    step["result"]["inside"] for step in observe_run["output"]["steps"] if step["tool"] == "check_scope"
                ),
            }

            # Changing settings after runs must not rewrite the historical endpoint.
            store.save_settings(
                {
                    "mode": "byok",
                    "base_url": "http://localhost:9/v1",
                    "model_name": "synthetic-minutes-after-change",
                    "timeout_seconds": "20",
                    "max_output_tokens": "900",
                    "daily_limit": "50",
                },
            )
            page.goto(base + f"/app/tasks/{rid}")
            with page.expect_download() as download_info:
                page.get_by_role("link", name="导出 JSON").click()
            changed_export_path = out / "export-after-settings-change.json"
            download_info.value.save_as(str(changed_export_path))
            changed_export = json.loads(changed_export_path.read_text(encoding="utf-8"))
            changed_boundary = changed_export["boundary"]
            historical_host = changed_boundary["model_endpoint"]["host"]
            manifest["export_after_settings_change"] = {
                "endpoint_host": historical_host,
                "expected_host": "127.0.0.1",
                "real_model_sent": changed_boundary["real_model_sent"],
                "synthetic_loopback": changed_boundary["model_endpoint"]["synthetic_loopback"],
                "requested_models": changed_boundary["requested_models"],
                "model_request_sent": changed_boundary["model_request_sent"],
            }
            if historical_host != "127.0.0.1":
                raise ValueError("settings change rewrote historical model endpoint")

            # Config drift: pending is canceled before any model call.
            page.goto(base + "/app/tasks/new")
            page.get_by_label("任务名称").fill("漂移任务")
            page.get_by_label("限定子目录").fill("drift")
            page.get_by_label("纪要文件名").fill("drift.md")
            page.get_by_label("会议原文 / 要点").fill(TRANSCRIPT)
            page.get_by_role("button", name="保存任务草稿").click()
            page.wait_for_load_state("networkidle")
            second = next(item for item in store.list(domain.KIND) if item["result"]["task"] == "漂移任务")
            page.goto(base + f"/app/tasks/{second['id']}")
            page.get_by_role("button", name="生成纪要").click()
            page.wait_for_load_state("networkidle")
            pending_url = page.url
            calls_before = fake.calls
            page.goto(base + "/app/settings/ai")
            page.get_by_label("模型名").fill("synthetic-minutes-v2")
            page.get_by_role("button", name="保存设置").click()
            page.wait_for_load_state("networkidle")
            page.goto(pending_url)
            page.get_by_role("button", name="确认并发送").click()
            page.wait_for_load_state("networkidle")
            drift_text = page.inner_text("body")
            shot(page, "19-config-drift-409.png")
            pending_id = pending_url.rstrip("/").split("/")[-1]
            manifest["drift_blocked"] = {
                "http_status": 409 if "配置已变化" in drift_text else 0,
                "message": "配置已变化，原确认作废" if "配置已变化" in drift_text else drift_text[:200],
                "model_calls_before": calls_before,
                "model_calls_after": fake.calls,
                "pending_status": (store.get_pending(pending_id) or {}).get("status", ""),
            }

            # Keyboard focus and mobile layout.
            page.goto(base + "/app")
            page.keyboard.press("Tab")
            page.keyboard.press("Tab")
            shot(page, "20-keyboard-focus.png")
            manifest["keyboard_focus"] = page.evaluate("document.activeElement?.textContent?.trim() || ''")

            mobile = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
            mobile_page = mobile.new_page()
            mobile_page.goto(base + "/app")
            mobile_page.wait_for_load_state("networkidle")
            manifest["horizontal_overflow"] = bool(
                mobile_page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
            )
            mobile_page.screenshot(path=str(out / "21-mobile-workbench.png"), full_page=True)
            shots.append("21-mobile-workbench.png")
            mobile_page.goto(base + f"/app/tasks/{rid}")
            mobile_page.wait_for_load_state("networkidle")
            mobile_page.screenshot(path=str(out / "22-mobile-task.png"), full_page=True)
            shots.append("22-mobile-task.png")
            mobile.close()

            # AI records page after all runs.
            page.goto(base + "/app/ai")
            shot(page, "23-ai-records.png")

            # Verify the secret never appears in rendered pages.
            for path in ["/", "/app", "/app/tasks", f"/app/tasks/{rid}", "/app/ai", "/app/settings/ai", "/help"]:
                page.goto(base + path)
                text = page.inner_text("body")
                if "sk-evidence-secret" in text:
                    manifest["key_leak"] = True
                if "sk-evidence" in text:
                    manifest["key_leak"] = True

            context.close()
            browser.close()

        manifest["synthetic_model_calls"] = fake.calls
        manifest["synthetic_http_targets"] = [{"path": path} for path in fake.targets]
        manifest["synthetic_http_hosts"] = sorted(set(fake.hosts))
        manifest["synthetic_key_seen"] = fake.key_seen
        manifest["model_base_url"] = model_url
        manifest["real_model_sent"] = export["boundary"]["real_model_sent"]
        manifest["non_loopback_hosts_observed"] = any(
            not host.startswith(("127.0.0.1", "localhost")) for host in fake.hosts
        )
        manifest["byok_runs"] = len([run for run in store.list_runs() if run["status"] == "succeeded"])
        manifest["local_runs"] = 0
        manifest["status_flow"] = ["draft", "generated", "reviewed", "approved", "completed"]
        manifest["screenshots"] = shots
        files = []
        for path in sorted(out.rglob("*")):
            if path.is_file():
                files.append(
                    {
                        "path": str(path.relative_to(out)).replace("\\", "/"),
                        "bytes": path.stat().st_size,
                        "sha256": sha256(path),
                    }
                )
        manifest["files"] = files
        manifest["file_count"] = len(files)
        (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"ok": True, "files": len(files), "model_calls": fake.calls}, ensure_ascii=False))
    finally:
        model_server.shutdown()
        web.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
