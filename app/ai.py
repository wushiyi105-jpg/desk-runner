"""Four model capabilities for Desk Runner: judge, explain, generate, observe."""

from __future__ import annotations

import json
from typing import Any

from . import domain, model
from .store import BudgetError, ConflictError

CAP_LABELS = {
    "judge": "判断纪要",
    "explain": "解释依据",
    "generate": "生成纪要",
    "observe": "观察目录",
}

SCHEMAS = {
    "judge": '{"verdict":"usable|needs_work|blocked","risk":"low|medium|high","findings":[{"qid":"...","finding":"..."}],"missing":["..."],"next_action":"...","confidence":0.0}',
    "explain": '{"title":"...","body":"...","citations":["..."],"uncertainties":["..."]}',
    "generate": '{"title":"...","body":"Markdown 纪要正文","suggestions":[{"qid":"...","suggestion":"..."}],"editable":true}',
    "observe": '{"action":"list_workspace|read_file|check_scope|finish","args":{},"reason":"..."}',
}


class AIError(RuntimeError):
    pass


def _context(item: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    result = item["result"]
    content = str(result.get("draft_content", ""))
    return {
        "record_id": item["id"],
        "task": result.get("task"),
        "root": result.get("root"),
        "filename": result.get("filename"),
        "status": result.get("status"),
        "requirements": result.get("requirements"),
        "transcript": result.get("transcript"),
        "draft_content": content[:12000],
        "draft_sha256": result.get("draft_sha256"),
        "review": result.get("review"),
        "recent_tasks": records,
    }


def _messages(
    capability: str,
    item: dict[str, Any],
    payload: dict[str, Any] | None,
    records: list[dict[str, Any]],
    history: list[dict[str, Any]] | None = None,
) -> list[dict[str, str]]:
    context = _context(item, records)
    if capability == "generate":
        system = (
            "你是 Desk Runner 的会议纪要撰写模型。只根据会议原文生成 Markdown 纪要，"
            "不得编造原文没有的负责人、日期或结论。必须包含 ## 议题、## 结论、## 行动项 三个小节。"
            "只返回 JSON，格式：" + SCHEMAS["generate"]
        )
        prompt = {
            "task": "根据会议原文生成可审阅的纪要草稿",
            "context": context,
            "user_input": payload or {},
            "rules": [
                "不得写入文件，只返回草稿正文",
                "行动项必须来自原文；缺失就写待补充",
                "正文至少 80 字",
            ],
        }
    elif capability == "judge":
        system = (
            "你是 Desk Runner 的纪要质量判断模型。检查纪要是否忠实于原文、是否包含议题/结论/行动项、"
            "行动项是否有负责人和截止时间。只返回 JSON，格式：" + SCHEMAS["judge"]
        )
        prompt = {
            "task": "判断纪要草稿是否可以交给用户采用",
            "context": context,
            "user_input": payload or {},
            "rules": [
                "verdict=usable 才能进入采用",
                "发现编造、缺行动项或负责人不明时给 needs_work",
                "越界、隐私或明显有害内容给 blocked",
            ],
        }
    elif capability == "explain":
        system = (
            "你是 Desk Runner 的解释模型。说明纪要为什么满足或不满足要求，引用原文或纪要中的具体位置。"
            "只返回 JSON，格式：" + SCHEMAS["explain"]
        )
        prompt = {"task": "解释纪要判断与目录边界", "context": context, "user_input": payload or {}}
    elif capability == "observe":
        prompt = {
            "task": "选择下一步目录观察动作",
            "context": context,
            "user_input": payload or {},
            "history": history or [],
            "tools": domain.TOOL_SPECS,
            "rules": [
                "只能选择已登记工具",
                "先列目录，再按需读取文件，最后 finish",
                "每次只选一个动作，最多 4 步",
            ],
        }
        system = (
            "你是 Desk Runner 的目录观察模型。只能调用已登记工具，不得访问限定目录之外。"
            "可用工具：" + ", ".join(tool["name"] for tool in domain.TOOL_SPECS) +
            "。只返回 JSON，格式：" + SCHEMAS["observe"]
        )
    else:
        raise AIError(f"未知模型能力: {capability}")
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
    ]


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        raise AIError("模型没有返回 JSON 对象")
    try:
        value = json.loads(cleaned[start:end + 1])
    except ValueError as exc:
        raise AIError(f"模型 JSON 解析失败: {exc}") from exc
    if not isinstance(value, dict):
        raise AIError("模型 JSON 必须是对象")
    return value


def parse_output(capability: str, text: str) -> dict[str, Any]:
    value = _extract_json(text)
    if capability == "generate":
        body = str(value.get("body", "")).strip()
        if len(body) < domain.MIN_MINUTES_CHARS:
            raise AIError("generate.body 过短")
        suggestions = value.get("suggestions") or []
        if not isinstance(suggestions, list):
            raise AIError("generate.suggestions 必须是数组")
        return {
            "title": str(value.get("title", "")).strip(),
            "body": body[: domain.MAX_MINUTES_CHARS],
            "suggestions": [
                {"qid": str(item.get("qid", "")), "suggestion": str(item.get("suggestion", ""))[:300]}
                for item in suggestions[:8]
                if isinstance(item, dict)
            ],
            "editable": bool(value.get("editable", True)),
        }
    if capability == "judge":
        verdict = str(value.get("verdict", ""))
        if verdict not in {"usable", "needs_work", "blocked"}:
            raise AIError("judge.verdict 非法")
        risk = str(value.get("risk", ""))
        if risk not in {"low", "medium", "high"}:
            raise AIError("judge.risk 非法")
        findings = value.get("findings") or []
        missing = value.get("missing") or []
        if not isinstance(findings, list) or not isinstance(missing, list):
            raise AIError("judge.findings/missing 必须是数组")
        try:
            confidence = float(value.get("confidence", 0.5))
        except (TypeError, ValueError) as exc:
            raise AIError("judge.confidence 必须是数字") from exc
        return {
            "verdict": verdict,
            "risk": risk,
            "confidence": max(0.0, min(1.0, confidence)),
            "findings": [
                {"qid": str(item.get("qid", "")), "finding": str(item.get("finding", ""))[:300]}
                for item in findings[:12]
                if isinstance(item, dict)
            ],
            "missing": [str(item)[:200] for item in missing[:12]],
            "next_action": str(value.get("next_action", ""))[:500],
        }
    if capability == "explain":
        body = str(value.get("body", "")).strip()
        if not body:
            raise AIError("explain.body 不能为空")
        citations = value.get("citations") or []
        uncertainties = value.get("uncertainties") or []
        if not isinstance(citations, list) or not isinstance(uncertainties, list):
            raise AIError("explain.citations/uncertainties 必须是数组")
        return {
            "title": str(value.get("title", "")).strip() or "纪要判断依据",
            "body": body[:4000],
            "citations": [str(item)[:200] for item in citations[:12]],
            "uncertainties": [str(item)[:200] for item in uncertainties[:12]],
        }
    if capability == "observe":
        action = str(value.get("action", ""))
        if action not in {tool["name"] for tool in domain.TOOL_SPECS}:
            raise AIError(f"observe.action 未登记工具：{action}")
        args = value.get("args")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise AIError("observe.args 必须是对象")
        return {"action": action, "args": args, "reason": str(value.get("reason", ""))[:800]}
    raise AIError("未知模型能力")


def _validate_capability(item: dict[str, Any], capability: str) -> None:
    status = item["result"].get("status")
    if capability == "generate" and status not in {"draft", "generated", "needs_work", "blocked"}:
        raise AIError("当前状态不能生成纪要")
    if capability == "judge" and status not in {"generated", "needs_work"}:
        raise AIError("先让模型生成纪要，再判断")
    if capability == "explain" and status in {"draft", "archived"}:
        raise AIError("草稿或归档任务不能解释")
    if capability not in CAP_LABELS:
        raise AIError("未知模型能力")


def _request(messages: list[dict[str, str]], settings: dict[str, Any]) -> dict[str, Any]:
    return {
        "model": settings["model_name"],
        "base_url": settings["base_url"],
        "messages": messages,
        "max_tokens": int(settings["max_output_tokens"]),
        "timeout_seconds": float(settings["timeout_seconds"]),
    }


def _preview(capability: str, item: dict[str, Any], request: dict[str, Any], settings: dict[str, Any], step: int) -> dict[str, Any]:
    messages = request["messages"]
    return {
        "capability": capability,
        "label": CAP_LABELS[capability],
        "record_id": item["id"],
        "step": step,
        "target": {"base_url": settings["base_url"], "model": settings["model_name"]},
        "system": messages[0]["content"],
        "user": messages[1]["content"],
        "max_output_tokens": int(settings["max_output_tokens"]),
        "timeout_seconds": float(settings["timeout_seconds"]),
        "input_chars": len(messages[0]["content"]) + len(messages[1]["content"]),
    }


def preview(store: Any, item: dict[str, Any], capability: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    settings = store.settings()
    if settings.get("mode") != "byok" or not settings.get("api_key"):
        raise AIError("请先在设置中配置 BYOK OpenAI 兼容端点和 Key")
    _validate_capability(item, capability)
    messages = _messages(capability, item, payload, store.context_records())
    request = _request(messages, settings)
    request["user_input"] = payload or {}
    send_digest = domain.digest(
        {"messages": messages, "record_version": item["version"], "capability": capability}
    )
    pending = store.create_pending(
        item,
        capability,
        request,
        _preview(capability, item, request, settings, 0),
        send_digest,
        store.config_digest(),
        0,
        [],
    )
    return {"pending": pending}


def _record_result(item: dict[str, Any], capability: str, output: dict[str, Any], model_name: str) -> dict[str, Any] | None:
    if capability == "generate":
        updated = domain.apply_generated(item["result"], output, generated_by_model=model_name)
        output["applied_status"] = updated["status"]
        output["draft_sha256"] = updated["draft_sha256"]
        return updated
    if capability == "judge":
        updated = domain.apply_judge(item["result"], output, judged_by_model=model_name)
        output["applied_status"] = updated["status"]
        output["applied_verdict"] = output.get("verdict")
        return updated
    return None


def confirm(store: Any, pending_id: str, item: dict[str, Any]) -> dict[str, Any]:
    pending = store.get_pending(pending_id)
    if not pending:
        raise AIError("待确认请求不存在")
    if pending["status"] != "pending":
        raise ConflictError(f"待确认请求状态为 {pending['status']}")
    if pending["config_digest"] != store.config_digest():
        store.cancel_pending(pending_id)
        raise ConflictError("配置已变化，原确认作废")
    expected = domain.digest(
        {
            "messages": pending["request"]["messages"],
            "record_version": item["version"],
            "capability": pending["capability"],
        }
    )
    if expected != pending["send_digest"]:
        store.cancel_pending(pending_id)
        raise ConflictError("评测或记录已变化，原确认作废")
    settings = store.settings()
    if settings.get("mode") != "byok" or not settings.get("api_key"):
        raise AIError("BYOK 配置不可用")
    claimed = store.claim_pending(pending_id, int(settings["daily_limit"]))
    facts = {
        **domain.endpoint_facts(
            str(settings.get("base_url", "")),
            "user_configured_byok" if settings.get("has_key") else "byok_without_key",
        ),
        "request_attempted": True,
        "request_sent": "unknown",
        "response_received": False,
        "model_call_succeeded": False,
        "validation_succeeded": False,
    }
    try:
        result = model.complete(settings, claimed["request"]["messages"])
        result_facts = result.get("facts") or {}
        facts.update(result_facts)
        if "request_sent" not in result_facts:
            facts.update(
                {
                    "request_sent": True,
                    "response_received": True,
                    "model_call_succeeded": True,
                }
            )
        parsed = parse_output(claimed["capability"], result["content"])
        record_result = _record_result(item, claimed["capability"], parsed, result["actual_model"])
        facts["validation_succeeded"] = True
        if claimed["capability"] == "observe":
            tool = parsed["action"]
            tool_result = domain.run_tool(item, tool, parsed.get("args") or {})
            history = claimed["tool_history"] + [
                {"tool": tool, "args": parsed.get("args") or {}, "result": tool_result, "reason": parsed.get("reason", "")}
            ]
            if tool == "finish":
                final_output = {
                    "title": "观察结论",
                    "summary": tool_result["summary"],
                    "status": tool_result["status"],
                    "steps": history,
                }
                run = store.finish_pending(
                    claimed,
                    final_output,
                    model=result["actual_model"],
                    latency_ms=result["latency_ms"],
                    input_tokens=result["input_tokens"],
                    output_tokens=result["output_tokens"],
                    input_data=claimed["request"],
                    send_facts=facts,
                )
                return {"kind": "run", "run": run}
            if len(history) >= 4:
                raise AIError("观察步骤已达 4 步上限")
            next_messages = _messages("observe", item, claimed["request"].get("user_input") or {}, store.context_records(), history)
            next_request = _request(next_messages, settings)
            next_preview = _preview("observe", item, next_request, settings, int(claimed["step"]) + 1)
            next_digest = domain.digest(
                {"messages": next_messages, "record_version": item["version"], "capability": "observe"}
            )
            run, next_pending = store.finish_pending_and_create_next(
                claimed,
                current_output=parsed,
                next_request=next_request,
                next_preview=next_preview,
                next_send_digest=next_digest,
                next_config_digest=store.config_digest(),
                next_step=int(claimed["step"]) + 1,
                next_tool_history=history,
                model=result["actual_model"],
                latency_ms=result["latency_ms"],
                input_tokens=result["input_tokens"],
                output_tokens=result["output_tokens"],
                send_facts=facts,
            )
            return {"kind": "pending", "pending": next_pending, "tool": tool}
        run = store.finish_pending(
            claimed,
            parsed,
            model=result["actual_model"],
            latency_ms=result["latency_ms"],
            input_tokens=result["input_tokens"],
            output_tokens=result["output_tokens"],
            input_data=claimed["request"],
            record_result=record_result,
            requested_model=result["requested_model"],
            actual_model=result["actual_model"],
            send_facts=facts,
        )
        return {"kind": "run", "run": run}
    except (AIError, ConflictError, BudgetError, ValueError) as exc:
        store.fail_pending(pending_id, str(exc), claimed.get("claim_token", ""), send_facts=facts)
        raise
    except Exception as exc:
        error_facts = getattr(exc, "facts", None)
        if isinstance(error_facts, dict):
            facts.update(error_facts)
        store.fail_pending(pending_id, str(exc), claimed.get("claim_token", ""), send_facts=facts)
        raise AIError(f"模型调用失败: {exc}") from exc
