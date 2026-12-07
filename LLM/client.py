"""DeepSeek 客户端封装：对话、流式输出、JSON 模式与工具调用。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

from openai import APIConnectionError, APIStatusError, APITimeoutError, AsyncOpenAI, OpenAI, RateLimitError

from config import settings

logger = logging.getLogger("xiwen.llm")


class LLMError(RuntimeError):
    """面向用户的模型调用错误。"""


_sync_client: OpenAI | None = None
_async_client: AsyncOpenAI | None = None


def _check_key() -> str:
    if not settings.DEEPSEEK_API_KEY:
        raise LLMError("未配置 DEEPSEEK_API_KEY，请在 .env 中填写后重启服务。")
    return settings.DEEPSEEK_API_KEY


def get_client() -> OpenAI:
    global _sync_client
    if _sync_client is None:
        _sync_client = OpenAI(
            api_key=_check_key(),
            base_url=settings.DEEPSEEK_BASE_URL,
            timeout=settings.LLM_TIMEOUT,
            max_retries=0,
        )
    return _sync_client


def get_async_client() -> AsyncOpenAI:
    global _async_client
    if _async_client is None:
        _async_client = AsyncOpenAI(
            api_key=_check_key(),
            base_url=settings.DEEPSEEK_BASE_URL,
            timeout=settings.LLM_TIMEOUT,
            max_retries=0,
        )
    return _async_client


def extra_body(thinking: bool | None = None) -> dict[str, Any]:
    """DeepSeek 扩展参数：thinking 开关与推理强度。"""
    body: dict[str, Any] = {}
    enabled = settings.DEEPSEEK_THINKING != "disabled" if thinking is None else thinking
    if not enabled:
        body["thinking"] = {"type": "disabled"}
    if settings.DEEPSEEK_EFFORT:
        body["effort"] = settings.DEEPSEEK_EFFORT
    return body


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, (APIConnectionError, APITimeoutError, RateLimitError)):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code in {408, 409, 429, 500, 502, 503, 504}
    return False


def _friendly_error(exc: Exception) -> str:
    if isinstance(exc, APIStatusError):
        code = exc.status_code
        detail = ""
        try:
            payload = exc.response.json()
            detail = str(payload.get("error", {}).get("message") or "")[:300]
        except Exception:
            pass
        if code == 401:
            return f"DeepSeek API Key 无效或已过期。{detail}".strip()
        if code == 402:
            return f"DeepSeek 账户余额不足，请充值后重试。{detail}".strip()
        if code == 429:
            return f"请求过于频繁，请稍后重试。{detail}".strip()
        return f"DeepSeek 接口返回错误（HTTP {code}）。{detail}".strip()
    if isinstance(exc, APITimeoutError):
        return "DeepSeek 请求超时，请稍后重试。"
    if isinstance(exc, APIConnectionError):
        return "无法连接 DeepSeek 服务，请检查网络或代理设置。"
    return f"模型调用失败：{exc}"


def chat(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    json_mode: bool = False,
    max_tokens: int | None = None,
    temperature: float | None = None,
    thinking: bool | None = None,
):
    """同步调用，带指数退避重试。"""
    client = get_client()
    last_exc: Exception | None = None
    for attempt in range(1, settings.LLM_MAX_RETRIES + 1):
        try:
            kwargs: dict[str, Any] = {
                "model": settings.DEEPSEEK_MODEL,
                "messages": messages,
                "max_tokens": max_tokens or settings.CHAT_MAX_TOKENS,
                "temperature": settings.LLM_TEMPERATURE if temperature is None else temperature,
            }
            body = extra_body(thinking)
            if body:
                kwargs["extra_body"] = body
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = tool_choice or "auto"
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            return client.chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            logger.warning("LLM 调用失败 (%s/%s): %s", attempt, settings.LLM_MAX_RETRIES, exc)
            if attempt >= settings.LLM_MAX_RETRIES or not _is_retryable(exc):
                break
            time.sleep(min(2 ** attempt, 8))
    raise LLMError(_friendly_error(last_exc or Exception("unknown")))


async def create_stream(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    thinking: bool | None = None,
    include_usage: bool = True,
):
    """异步创建流式响应（带首次连接重试）。"""
    client = get_async_client()
    last_exc: Exception | None = None
    for attempt in range(1, settings.LLM_MAX_RETRIES + 1):
        try:
            kwargs: dict[str, Any] = {
                "model": settings.DEEPSEEK_MODEL,
                "messages": messages,
                "stream": True,
                "max_tokens": max_tokens or settings.CHAT_MAX_TOKENS,
                "temperature": settings.LLM_TEMPERATURE if temperature is None else temperature,
            }
            body = extra_body(thinking)
            if body:
                kwargs["extra_body"] = body
            if include_usage:
                kwargs["stream_options"] = {"include_usage": True}
            if tools:
                kwargs["tools"] = tools
                kwargs["tool_choice"] = tool_choice or "auto"
            return await client.chat.completions.create(**kwargs)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            logger.warning("LLM 流式调用失败 (%s/%s): %s", attempt, settings.LLM_MAX_RETRIES, exc)
            if attempt >= settings.LLM_MAX_RETRIES or not _is_retryable(exc):
                break
            await asyncio.sleep(min(2 ** attempt, 8))
    raise LLMError(_friendly_error(last_exc or Exception("unknown")))


def extract_text(response: Any) -> str:
    try:
        return response.choices[0].message.content or ""
    except Exception:
        return ""


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)


def loads_json(raw: str) -> dict[str, Any]:
    """尽量从模型输出中解析 JSON 对象。"""
    text = (raw or "").strip()
    if not text:
        raise ValueError("模型返回为空")
    fence = _FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        data = json.loads(text[start : end + 1])
        if isinstance(data, dict):
            return data
    raise ValueError("模型输出不是合法 JSON 对象")


def chat_json(
    system_prompt: str,
    user_prompt: str,
    *,
    max_tokens: int | None = None,
    temperature: float = 0.2,
    thinking: bool = False,
) -> dict[str, Any]:
    """JSON 模式调用，解析失败时自动请求修复一次。"""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    raw = ""
    last_err: Exception | None = None
    for attempt in range(2):
        response = chat(
            messages,
            json_mode=True,
            max_tokens=max_tokens or settings.ANALYSIS_MAX_TOKENS,
            temperature=temperature,
            thinking=thinking,
        )
        raw = extract_text(response)
        try:
            return loads_json(raw)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt == 0:
                messages.extend(
                    [
                        {"role": "assistant", "content": raw[:6000]},
                        {
                            "role": "user",
                            "content": f"上面的输出不是合法的 JSON 对象（{exc}）。请只输出修正后的完整 JSON，不要包含任何其他文字或代码围栏。",
                        },
                    ]
                )
    raise LLMError(f"模型未能返回可解析的 JSON：{last_err}")


def usage_dict(response: Any) -> dict[str, Any]:
    usage = getattr(response, "usage", None)
    if not usage:
        return {}
    return {
        "prompt_tokens": getattr(usage, "prompt_tokens", None),
        "completion_tokens": getattr(usage, "completion_tokens", None),
        "total_tokens": getattr(usage, "total_tokens", None),
    }
