"""Desk Runner domain: minutes draft, model gate, approved file write."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

TITLE = "Desk Runner"
TAGLINE = "在限定目录内生成会议纪要，模型起草、程序守边界、用户确认后写盘。"
KIND = "desk_task"
VERSION = "0.2.0"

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
    "completed": "已写入",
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
        if status != "approved":
            raise ValueError("只有已采用的纪要才能写入")
        return _execute(result)
    if action == "archive":
        if status in {"draft", "generated"}:
            raise ValueError("草稿尚未完成，不能归档")
        result["status"] = "archived"
        result["summary"] = f"{result['task']}: 已归档"
        return result
    raise ValueError("未知操作")


def _execute(result: dict[str, Any]) -> dict[str, Any]:
    content = str(result.get("draft_content", ""))
    if not content:
        raise ValueError("没有可写入的纪要内容")
    if hashlib.sha256(content.encode("utf-8")).hexdigest() != result.get("draft_sha256"):
        raise ValueError("纪要内容与模型生成版本不一致，请重新判断")
    base = _base()
    root_path = _safe(base, result["root"])
    target = _safe(root_path, result["filename"])
    root_path.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(content, encoding="utf-8")
    os.replace(temp, target)
    digest_value = hashlib.sha256(target.read_bytes()).hexdigest()
    updated = dict(result)
    updated["receipt"] = [
        {
            "op": "write",
            "path": str(target.relative_to(base)),
            "bytes": target.stat().st_size,
            "sha256": digest_value,
        },
        {
            "op": "list",
            "files": sorted(str(p.relative_to(base)) for p in root_path.rglob("*") if p.is_file()),
        },
    ]
    updated["status"] = "completed"
    updated["summary"] = f"{result['task']}: 已写入 {target.relative_to(base)} ({target.stat().st_size} B)"
    return updated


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
    return {"created": created, "generated": generated, "reviewed": reviewed, "completed": _execute(approved)}
