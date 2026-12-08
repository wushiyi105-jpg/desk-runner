"""Minimal OpenAI-compatible chat client. No retries, no hidden fallback."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any


class ModelError(RuntimeError):
    def __init__(self, message: str, facts: dict[str, Any] | None = None):
        super().__init__(message)
        self.facts = facts or {}


def complete(settings: dict[str, Any], messages: list[dict[str, str]]) -> dict[str, Any]:
    base_url = str(settings.get("base_url", "")).strip().rstrip("/")
    api_key = str(settings.get("api_key", "")).strip()
    model_name = str(settings.get("model_name", "")).strip()
    if not base_url or not api_key or not model_name:
        raise ModelError(
            "BYOK 配置不完整",
            {"request_attempted": False, "request_sent": False, "response_received": False},
        )
    payload = {
        "model": model_name,
        "messages": messages,
        "temperature": 0,
        "max_tokens": int(settings.get("max_output_tokens", 900)),
    }
    request = urllib.request.Request(
        base_url + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=float(settings.get("timeout_seconds", 20))) as response:
            body = response.read(2_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read(2000).decode("utf-8", "replace")
        raise ModelError(
            f"模型端点 HTTP {exc.code}: {detail[:400]}",
            {
                "request_attempted": True,
                "request_sent": True,
                "response_received": True,
                "model_call_succeeded": False,
            },
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ModelError(
            f"模型端点连接失败: {exc}",
            {
                "request_attempted": True,
                "request_sent": "unknown",
                "response_received": False,
                "model_call_succeeded": False,
            },
        ) from exc
    latency_ms = int((time.monotonic() - started) * 1000)
    try:
        data = json.loads(body)
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ModelError(
            "模型响应缺少 choices[0].message.content",
            {
                "request_attempted": True,
                "request_sent": True,
                "response_received": True,
                "model_call_succeeded": False,
            },
        ) from exc
    if not isinstance(content, str) or not content.strip():
        raise ModelError(
            "模型返回空内容",
            {
                "request_attempted": True,
                "request_sent": True,
                "response_received": True,
                "model_call_succeeded": False,
            },
        )
    usage = data.get("usage") or {}
    return {
        "content": content,
        "requested_model": model_name,
        "actual_model": str(data.get("model") or model_name),
        "latency_ms": latency_ms,
        "input_tokens": int(usage.get("prompt_tokens", 0) or 0),
        "output_tokens": int(usage.get("completion_tokens", 0) or 0),
        "facts": {
            "request_attempted": True,
            "request_sent": True,
            "response_received": True,
            "model_call_succeeded": True,
            "validation_succeeded": False,
        },
    }
