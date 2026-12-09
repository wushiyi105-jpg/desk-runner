"""Desk Runner domain: minutes draft, model gate, approved file write."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import posixpath
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

LOGGER = logging.getLogger(__name__)

TITLE = "Desk Runner"
TAGLINE = "在限定目录内生成会议纪要，模型起草、程序守边界、用户确认后写盘。"
KIND = "desk_task"
VERSION = "0.3.2"

FIELDS = [
    {
        "name": "task",
        "label": "任务名称",
        "type": "text",
        "required": True,
        "placeholder": "产品周会纪要",
    },
    {
        "name": "root",
        "label": "限定子目录",
        "type": "text",
        "required": True,
        "placeholder": "meeting-notes",
    },
    {
        "name": "filename",
        "label": "纪要文件名",
        "type": "text",
        "required": True,
        "placeholder": "2026-12-07-product-weekly.md",
    },
    {
        "name": "transcript",
        "label": "会议原文 / 要点",
        "type": "textarea",
        "required": True,
        "placeholder": "粘贴会议记录或要点，模型据此生成纪要",
    },
    {
        "name": "requirements",
        "label": "纪要要求",
        "type": "textarea",
        "required": False,
        "placeholder": "包含：议题、结论、行动项；行动项需有负责人和截止时间",
    },
]

ACTIONS = [
    {"value": "approve", "label": "采用这份纪要"},
    {"value": "execute", "label": "写入限定目录"},
    {"value": "archive", "label": "归档"},
]

TOOL_SPECS = [
    {
        "name": "list_workspace",
        "description": "列出限定目录内已有文件及字节数",
        "args": {},
    },
    {
        "name": "read_file",
        "description": "读取限定目录内的文本文件，最多 8192 字符",
        "args": {"name": "相对限定目录的文件名"},
    },
    {
        "name": "check_scope",
        "description": "检查一个相对路径是否仍在限定目录内",
        "args": {"path": "待检查的相对路径"},
    },
    {
        "name": "finish",
        "description": "结束观察并给出摘要",
        "args": {"note": "可选摘要"},
    },
]

STATUS_LABELS = {
    "draft": "待模型生成",
    "generated": "待模型判断",
    "reviewed": "模型判断可用",
    "needs_work": "模型要求修改",
    "blocked": "模型判定阻断",
    "approved": "已采用",
    "writing": "写入中",
    "completed": "已写入",
    "recovery_required": "恢复失败·保留现场",
    "archived": "已归档",
}

MIN_MINUTES_CHARS = 80
MAX_MINUTES_CHARS = 20000
MAX_TRANSCRIPT_CHARS = 20000


def _base() -> Path:
    return Path(os.environ.get("DESK_ROOT", "data/desk-root")).resolve()


def _safe(base: Path, relative: str) -> Path:
    text = str(relative or "").strip().replace("\\", "/")
    if not text:
        raise ValueError("路径不能为空")
    candidate = Path(text)
    if candidate.is_absolute():
        raise ValueError("只允许限定目录内的相对路径")
    target = (base / candidate).resolve()
    if target != base and base not in target.parents:
        raise ValueError("路径越界")
    return target


def target_key(relative: str) -> str:
    """Stable, case-insensitive key for coordinating one physical target."""
    text = str(relative or "").strip().replace("\\", "/")
    key = posixpath.normpath(text)
    while key.startswith("./"):
        key = key[2:]
    return key.casefold()


def endpoint_facts(base_url: str, source: str) -> dict[str, Any]:
    """Record non-sensitive endpoint facts at call time; never persist credentials."""
    parsed = urlparse(str(base_url or "").strip())
    return {
        "endpoint_scheme": parsed.scheme,
        "endpoint_host": (parsed.hostname or "").lower(),
        "endpoint_port": parsed.port or "",
        "endpoint_source": source,
    }


def digest(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create(payload: dict[str, Any], existing: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    task = str(payload.get("task", "")).strip()
    if not task:
        raise ValueError("任务名称不能为空")
    root = str(payload.get("root", "")).strip()
    if not root:
        raise ValueError("限定子目录不能为空")
    base = _base()
    root_path = _safe(base, root)
    if root_path == base:
        raise ValueError("限定子目录不能是根目录本身")
    filename = str(payload.get("filename", "")).strip().replace("\\", "/")
    if not filename:
        raise ValueError("纪要文件名不能为空")
    if not filename.lower().endswith(".md"):
        raise ValueError("纪要文件必须是 .md")
    _safe(root_path, filename)
    transcript = str(payload.get("transcript", "")).strip()
    if not transcript:
        raise ValueError("会议原文不能为空")
    if len(transcript) > MAX_TRANSCRIPT_CHARS:
        raise ValueError(f"会议原文不能超过 {MAX_TRANSCRIPT_CHARS} 字")
    requirements = str(payload.get("requirements", "")).strip() or "包含议题、结论、行动项；行动项有负责人和截止时间。"
    return {
        "task": task,
        "root": root,
        "filename": filename,
        "transcript": transcript,
        "requirements": requirements,
        "status": "draft",
        "draft_content": "",
        "draft_sha256": "",
        "review": None,
        "decision_source": "none",
        "generated_by_model": None,
        "judged_by_model": None,
        "receipt": [],
        "checks": [
            {"name": "root_scope", "ok": True, "detail": str(root_path.relative_to(base))},
            {"name": "markdown_name", "ok": True, "detail": filename},
        ],
        "summary": f"{task}: 等待模型生成纪要草稿",
    }


def apply_generated(result: dict[str, Any], output: dict[str, Any], *, generated_by_model: str) -> dict[str, Any]:
    status = str(result.get("status", ""))
    if status not in {"draft", "generated", "needs_work", "blocked"}:
        raise ValueError("当前状态不能重新生成纪要")
    body = str(output.get("body", "")).strip()
    if len(body) < MIN_MINUTES_CHARS:
        raise ValueError(f"模型生成的纪要过短，至少 {MIN_MINUTES_CHARS} 字")
    if len(body) > MAX_MINUTES_CHARS:
        raise ValueError(f"模型生成的纪要过长，最多 {MAX_MINUTES_CHARS} 字")
    if "## " not in body:
        raise ValueError("模型生成的纪要缺少 Markdown 小节标题")
    updated = dict(result)
    updated["title"] = str(output.get("title", "")).strip() or result.get("task", "")
    updated["draft_content"] = body
    updated["draft_sha256"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    updated["status"] = "generated"
    updated["decision_source"] = "model"
    updated["generated_by_model"] = generated_by_model
    updated["review"] = None
    updated["summary"] = f"{result['task']}: 模型已生成 {len(body)} 字纪要，等待判断"
    updated["checks"] = [
        {"name": "body_length", "ok": True, "detail": f"{len(body)} 字"},
        {"name": "markdown_sections", "ok": True, "detail": "包含 ## 小节"},
        {"name": "root_scope", "ok": True, "detail": result["root"]},
    ]
    return updated


def apply_judge(result: dict[str, Any], output: dict[str, Any], *, judged_by_model: str) -> dict[str, Any]:
    if result.get("status") not in {"generated", "needs_work"}:
        raise ValueError("先让模型生成纪要，再判断")
    verdict = str(output.get("verdict", ""))
    if verdict not in {"usable", "needs_work", "blocked"}:
        raise ValueError("judge.verdict 必须是 usable/needs_work/blocked")
    updated = dict(result)
    updated["judged_by_model"] = judged_by_model
    updated["decision_source"] = "model"
    updated["review"] = {
        "verdict": verdict,
        "risk": str(output.get("risk", "")),
        "confidence": float(output.get("confidence", 0.0)),
        "findings": output.get("findings") or [],
        "missing": output.get("missing") or [],
        "next_action": str(output.get("next_action", "")),
    }
    updated["status"] = {"usable": "reviewed", "needs_work": "needs_work", "blocked": "blocked"}[verdict]
    updated["summary"] = f"{result['task']}: 模型判断 {verdict}"
    return updated


def prepare_execute(record: dict[str, Any]) -> dict[str, Any]:
    result = dict(record.get("result") or {})
    if result.get("status") != "approved":
        raise ValueError("只有已采用的纪要才能写入")
    content = str(result.get("draft_content", ""))
    if not content:
        raise ValueError("没有可写入的纪要内容")
    content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
    if content_sha256 != result.get("draft_sha256"):
        raise ValueError("纪要内容与模型生成版本不一致，请重新判断")
    base = _base()
    root_path = _safe(base, result["root"])
    filename = str(result.get("filename", "")).strip().replace("\\", "/")
    if not filename.lower().endswith(".md"):
        raise ValueError("纪要文件必须是 .md")
    target = _safe(root_path, filename)
    previous_exists = target.is_file()
    previous_bytes = target.read_bytes() if previous_exists else b""
    previous_content = previous_bytes.decode("utf-8", "replace") if previous_exists else ""
    return {
        "target": target.relative_to(base).as_posix(),
        "content": content,
        "content_sha256": content_sha256,
        "previous_exists": previous_exists,
        "previous_content": previous_content,
        "previous_bytes": previous_bytes,
        "previous_sha256": hashlib.sha256(previous_bytes).hexdigest() if previous_exists else "",
    }


class RecoveryConflict(RuntimeError):
    pass


def _restore_previous(intent: dict[str, Any], target: Path) -> None:
    """Restore the exact previous bytes, refusing to overwrite third-party content.

    A missing target with a recorded previous file is restored. A target that is
    neither the new content nor the recorded previous content is left untouched
    and raised as a conflict; recovery must never overwrite an unrelated file.
    """
    current_exists = target.is_file()
    current_sha256 = hashlib.sha256(target.read_bytes()).hexdigest() if current_exists else ""
    if intent["previous_exists"]:
        if current_exists and current_sha256 == intent["previous_sha256"]:
            return
        if current_exists and current_sha256 != intent["content_sha256"]:
            raise RecoveryConflict("目标文件内容已变化，未覆盖第三方内容")
        source = intent.get("previous_bytes")
        if source is None or not intent.get("previous_bytes_exact", True):
            source = str(intent.get("previous_content", "")).encode("utf-8")
            if hashlib.sha256(source).hexdigest() != intent["previous_sha256"]:
                raise RecoveryConflict("缺少原始字节，拒绝用文本替换恢复")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f"{target.name}.restore.{intent['id']}.tmp")
        temp.write_bytes(source)
        try:
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)
        restored_sha256 = hashlib.sha256(target.read_bytes()).hexdigest()
        if restored_sha256 != intent["previous_sha256"]:
            raise RecoveryConflict("恢复后文件摘要与旧文件不一致")
        return
    if current_exists and current_sha256 == intent["content_sha256"]:
        target.unlink()
        return
    if current_exists:
        raise RecoveryConflict("目标文件不是本次写入内容，未删除第三方内容")


def _completion_result(intent: dict[str, Any], target: Path, *, recovered: bool) -> dict[str, Any]:
    base = _base()
    result = dict(intent["record_snapshot"])
    root_path = _safe(base, result["root"])
    data = target.read_bytes()
    digest_value = hashlib.sha256(data).hexdigest()
    result["status"] = "completed"
    result["write_intent"] = {"id": intent["id"], "state": "committed"}
    result["write_error"] = ""
    result["receipt"] = [
        {
            "op": "write",
            "path": str(target.relative_to(base)),
            "bytes": target.stat().st_size,
            "sha256": digest_value,
            "write_id": intent["id"],
            "previous_exists": bool(intent["previous_exists"]),
            "previous_sha256": intent["previous_sha256"],
            "recovered": bool(recovered),
        },
        {
            "op": "list",
            "files": sorted(str(p.relative_to(base)) for p in root_path.rglob("*") if p.is_file()),
        },
    ]
    result["summary"] = f"{result['task']}: 已写入 {target.relative_to(base)} ({target.stat().st_size} B)"
    if recovered:
        result["write_recovery"] = {
            "recovered": True,
            "write_id": intent["id"],
            "reason": "启动恢复：文件摘要与写入意图一致，补记完成状态",
        }
    return result


def _failed_result(intent: dict[str, Any], error: str) -> dict[str, Any]:
    result = dict(intent["record_snapshot"])
    result["status"] = "approved"
    result["write_error"] = str(error)[:1000]
    result["write_intent"] = {"id": intent["id"], "state": "failed"}
    result["summary"] = f"{result.get('task', '')}: 写入失败，已回滚，可重试"
    return result


def execute(store: Any, record: dict[str, Any], expected_version: int | None = None) -> dict[str, Any]:
    """Claim, write and complete under a durable write intent."""
    from .store import ConflictError

    plan = prepare_execute(record)
    intent = store.begin_execute(record, plan, expected_version=expected_version)
    base = _base()
    target = _safe(base, intent["target"])
    temp = target.with_name(f"{target.name}.{intent['id']}.tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(temp, "xb") as handle:
            handle.write(intent["content"].encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except Exception as exc:
        try:
            temp.unlink()
        except OSError:
            pass
        restore_error: Exception | None = None
        try:
            _restore_previous(intent, target)
        except Exception as restore_exc:
            restore_error = restore_exc
            LOGGER.exception("恢复旧文件失败，保留现场")
        try:
            if restore_error is None:
                store.fail_execute(intent["id"], str(exc), fallback_result=_failed_result(intent, str(exc)))
            else:
                store.mark_recovery_required(
                    intent["id"],
                    f"写入失败：{exc}；恢复旧文件失败：{restore_error}",
                )
        except Exception:
            LOGGER.exception("回滚写入状态失败")
        raise
    try:
        completed = _completion_result(intent, target, recovered=False)
        return store.complete_execute(intent["id"], completed)
    except Exception as exc:
        raise ConflictError("纪要文件已写入，但状态提交未完成；下一次启动会自动恢复") from exc


def recover_executions(store: Any, base: Path | None = None) -> list[str]:
    """Reconcile durable write intents after a crash or failed DB commit.

    Recovery never claims success unless the original bytes are verified. If the
    target changed to unrelated content, or the restore cannot be completed, the
    task stays ``recovery_required`` with its pending intent so a later start or
    an explicit retry can continue from the preserved scene.
    """
    base_path = Path(base or _base())
    recovered: list[str] = []
    for intent in store.list_write_intents("pending"):
        target = None
        try:
            target = _safe(base_path, intent["target"])
            current_sha256 = (
                hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else ""
            )
            if current_sha256 == intent["content_sha256"]:
                try:
                    completed = _completion_result(intent, target, recovered=True)
                    store.complete_recovery(intent["id"], completed)
                    recovered.append(intent["id"])
                    continue
                except Exception as exc:
                    LOGGER.exception("恢复完成写入失败")
                    store.mark_recovery_required(
                        intent["id"], f"恢复完成写入失败：{exc}；现场已保留"
                    )
                    continue
            if intent["previous_exists"] and current_sha256 == intent["previous_sha256"]:
                message = "启动恢复：文件已是旧内容，未覆盖"
                store.fail_execute(intent["id"], message, fallback_result=_failed_result(intent, message))
                continue
            if not intent["previous_exists"] and not current_sha256:
                message = "启动恢复：新文件尚未产生，无需回滚"
                store.fail_execute(intent["id"], message, fallback_result=_failed_result(intent, message))
                continue
            try:
                _restore_previous(intent, target)
            except Exception as restore_exc:
                LOGGER.exception("恢复旧文件失败，保留现场")
                store.mark_recovery_required(
                    intent["id"],
                    f"启动恢复失败：{restore_exc}",
                )
                continue
            message = "启动恢复：写入未完成，已核验恢复旧文件"
            store.fail_execute(intent["id"], message, fallback_result=_failed_result(intent, message))
        except Exception:
            LOGGER.exception("恢复写入意图失败")
            try:
                if target is not None:
                    store.mark_recovery_required(intent["id"], "启动恢复异常，现场已保留")
            except Exception:
                LOGGER.exception("标记恢复失败状态失败")
            continue
    return recovered


def act(record: dict[str, Any], action: str, form: dict[str, Any]) -> dict[str, Any]:
    result = dict(record["result"])
    status = result.get("status")
    if action == "approve":
        if status != "reviewed":
            raise ValueError("只有模型判断可用的纪要才能采用")
        result["status"] = "approved"
        result["summary"] = f"{result['task']}: 已采用，等待写入"
        return result
    if action == "execute":
        raise ValueError("写入必须通过存储领取的 execute 流程")
    if action == "archive":
        if status in {"draft", "generated", "writing", "recovery_required"}:
            raise ValueError("草稿未完成、正在写入或等待恢复，不能归档")
        result["status"] = "archived"
        result["summary"] = f"{result['task']}: 已归档"
        return result
    raise ValueError("未知操作")


def model_provenance(runs: list[dict[str, Any]], settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Derive export facts from run/pending snapshots; never rewrite history.

    ``settings`` is accepted for older callers but intentionally ignored. The
    current settings can describe a different endpoint than the historical run,
    so endpoint and send facts come from each run's durable ``send_facts``.
    A loopback endpoint is not by itself evidence of a synthetic model.
    """
    del settings
    summaries: list[dict[str, Any]] = []
    for run in runs:
        facts = run.get("send_facts") or {}
        legacy_success = run.get("status") == "succeeded"
        request_sent = facts.get("request_sent")
        if request_sent is None:
            request_sent = True if legacy_success else "unknown"
        response_received = facts.get("response_received")
        if response_received is None:
            response_received = True if legacy_success else "unknown"
        model_call_succeeded = bool(facts.get("model_call_succeeded", legacy_success))
        validation_succeeded = bool(facts.get("validation_succeeded", legacy_success))
        summaries.append(
            {
                "attempted": bool(
                    facts.get("request_attempted", bool(run.get("send_digest", "")) or legacy_success)
                ),
                "request_sent": request_sent,
                "response_received": response_received,
                "model_call_succeeded": model_call_succeeded,
                "validation_succeeded": validation_succeeded,
                "status": run.get("status", ""),
                "requested_model": str(run.get("requested_model", "")),
                "actual_model": str(run.get("actual_model", "")),
                "send_facts": facts,
            }
        )
    attempted = [item for item in summaries if item["attempted"]]
    sent = [item for item in attempted if item["request_sent"] is True]
    maybe_sent = [item for item in attempted if item["request_sent"] == "unknown"]
    responded = [item for item in attempted if item["response_received"] is True]
    model_calls = [item for item in attempted if item["model_call_succeeded"]]
    validations = [item for item in attempted if item["validation_succeeded"]]
    failed = [item for item in attempted if item["status"] == "failed"]
    if not attempted:
        model_request_sent: bool | str = False
        request_sent_basis = "no_request"
    elif sent:
        model_request_sent = True
        request_sent_basis = "response_received_or_sent_fact"
    elif maybe_sent:
        model_request_sent = "unknown"
        request_sent_basis = "request_maybe_sent"
    else:
        model_request_sent = False
        request_sent_basis = "request_not_sent"
    if not attempted:
        real_model_sent: bool | str = False
        real_basis = "no_request"
    elif sent or maybe_sent:
        real_model_sent = "unknown"
        real_basis = "endpoint_identity_unverified"
    else:
        real_model_sent = False
        real_basis = "request_not_sent"
    hosts = sorted(
        {
            str(item["send_facts"].get("endpoint_host", ""))
            for item in attempted
            if item["send_facts"].get("endpoint_host")
        }
    )
    schemes = sorted(
        {
            str(item["send_facts"].get("endpoint_scheme", ""))
            for item in attempted
            if item["send_facts"].get("endpoint_scheme")
        }
    )
    ports = sorted(
        {
            str(item["send_facts"].get("endpoint_port", ""))
            for item in attempted
            if item["send_facts"].get("endpoint_port")
        }
    )
    sources = sorted(
        {
            str(item["send_facts"].get("endpoint_source", ""))
            for item in attempted
            if item["send_facts"].get("endpoint_source")
        }
    )
    loopback = any(host in {"127.0.0.1", "localhost", "::1"} for host in hosts)
    requested = sorted({item["requested_model"] for item in attempted if item["requested_model"]})
    actual = sorted({item["actual_model"] for item in attempted if item["actual_model"]})
    return {
        "model_request_attempted": bool(attempted),
        "model_request_sent": model_request_sent,
        "model_request_succeeded": bool(model_calls),
        "model_validation_succeeded": bool(validations),
        "model_request_failed": bool(failed),
        "model_request_sent_basis": request_sent_basis,
        "model_request_count": len(attempted),
        "model_endpoint": {
            "source": sources[0] if len(sources) == 1 else ("mixed" if sources else "unknown"),
            "sources": sources,
            "host": hosts[0] if len(hosts) == 1 else ("mixed" if hosts else ""),
            "hosts": hosts,
            "scheme": schemes[0] if len(schemes) == 1 else ("mixed" if schemes else ""),
            "schemes": schemes,
            "ports": ports,
            "loopback_endpoint": loopback,
            "synthetic_loopback": "unknown",
            "endpoint_identity": "unknown",
        },
        "request_facts": {
            "attempted": bool(attempted),
            "request_sent": model_request_sent,
            "response_received": True if responded else ("unknown" if maybe_sent else False),
            "model_call_succeeded": bool(model_calls),
            "validation_succeeded": bool(validations),
        },
        "requested_models": requested,
        "actual_models": actual,
        "real_model_sent": real_model_sent,
        "real_model_sent_basis": real_basis,
        "key_material_included": False,
        "root_scope_required": True,
        "model_gate_required": True,
        "write_after_user_confirmation": True,
    }


def run_tool(record: dict[str, Any], tool: str, args: dict[str, Any]) -> dict[str, Any]:
    result = record["result"]
    base = _base()
    root_path = _safe(base, result["root"])
    if tool == "list_workspace":
        files = []
        if root_path.exists():
            for path in sorted(root_path.rglob("*")):
                if path.is_file():
                    files.append({"name": str(path.relative_to(root_path)), "bytes": path.stat().st_size})
        return {"files": files[:200], "count": len(files), "summary": f"限定目录内 {len(files)} 个文件"}
    if tool == "read_file":
        name = str(args.get("name", "")).strip()
        if not name:
            raise ValueError("read_file 缺少 name")
        target = _safe(root_path, name)
        if not target.is_file():
            raise ValueError("文件不存在")
        raw = target.read_bytes()[:8192]
        text = raw.decode("utf-8", "replace")
        return {
            "name": name,
            "bytes": target.stat().st_size,
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "content": text,
            "truncated": target.stat().st_size > len(raw),
        }
    if tool == "check_scope":
        path = str(args.get("path", "")).strip()
        if not path:
            raise ValueError("check_scope 缺少 path")
        try:
            target = _safe(root_path, path)
            return {"path": path, "inside": True, "normalized": str(target.relative_to(base))}
        except ValueError:
            return {"path": path, "inside": False, "normalized": ""}
    if tool == "finish":
        return {
            "summary": str(args.get("note", "")).strip() or "观察完成：限定目录和纪要文件已核对。",
            "status": "observed",
        }
    raise ValueError(f"未登记工具: {tool}")


def demo() -> dict[str, Any]:
    created = create(
        {
            "task": "产品周会纪要",
            "root": "demo",
            "filename": "product-weekly.md",
            "transcript": "讨论登录改版、埋点补齐和下周灰度。王敏负责埋点，周五前完成；李哲负责灰度名单。",
            "requirements": "包含议题、结论、行动项；行动项有负责人和截止时间。",
        }
    )
    generated = apply_generated(
        created,
        {
            "title": "产品周会纪要",
            "body": "## 议题\n- 登录改版\n- 埋点补齐\n\n## 结论\n本周完成埋点补齐，下周进入灰度。\n\n## 行动项\n- 王敏：周五前完成埋点补齐。\n- 李哲：周五前提交灰度名单。\n",
            "suggestions": [{"qid": "root", "suggestion": "确认 demo 目录可写。"}],
            "editable": True,
        },
        generated_by_model="demo",
    )
    reviewed = apply_judge(
        generated,
        {
            "verdict": "usable",
            "risk": "low",
            "confidence": 0.9,
            "findings": [{"qid": "required", "finding": "议题、结论、行动项齐全。"}],
            "missing": [],
            "next_action": "采用并写入 demo 目录。",
        },
        judged_by_model="demo",
    )
    approved = act({"result": reviewed}, "approve", {})
    import tempfile

    from .store import Store

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "app.db")
        saved = store.save(KIND, created, approved)
        completed = execute(store, saved)
    return {"created": created, "generated": generated, "reviewed": reviewed, "completed": completed["result"]}
