from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from socket import timeout as TimeoutError
from urllib.request import Request, urlopen
from urllib.parse import urlsplit

from .base import ChatProvider, ProviderError


class OpenAICompatibleProvider(ChatProvider):
    def __init__(self, *, api_base: str, api_key: str, model: str, timeout: int, temperature: float, max_tokens: int):
        if not api_base or not model:
            raise ProviderError("openai_compatible 需要 MCAI_API_BASE 和 MCAI_MODEL")
        self._url = f"{api_base}/chat/completions"
        self._api_key = api_key
        self._model = model
        self._timeout = timeout
        self._temperature = temperature
        self._max_tokens = max_tokens
        host = (urlsplit(api_base).hostname or "").lower()
        self._disable_thinking = host == "api.deepseek.com" and model.startswith("deepseek-v4-")

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(2):
            try:
                raw = self._post(messages, tools=tools, tool_choice=tool_choice)
            except (HTTPError, URLError, TimeoutError) as error:
                last_error = error
                if attempt == 0 and isinstance(error, HTTPError) and error.code in {400, 422}:
                    error.close()
                    # Some endpoints reject the tools payload; retry without tools so the
                    # agent can still get a textual reply and decide what to do.
                    tools = None
                    tool_choice = None
                    continue
                detail = _safe_read(error) if isinstance(error, HTTPError) else str(error)
                raise ProviderError(f"无法调用模型接口：{detail}") from error
            return parse_response(raw)
        raise ProviderError(f"模型接口没有返回可用内容：{last_error or '空响应'}")

    def _post(
        self,
        messages: list[dict[str, str]],
        *,
        tools: list[dict[str, Any]] | None,
        tool_choice: str | None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"
        if self._disable_thinking:
            body["thinking"] = {"type": "disabled"}
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = Request(self._url, data=payload, headers=headers, method="POST")
        with urlopen(request, timeout=self._timeout) as response:
            parsed = json.loads(response.read().decode("utf-8"))
        if not isinstance(parsed, dict):
            raise json.JSONDecodeError("response is not an object", "", 0)
        return parsed


def parse_response(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize an OpenAI/DeepSeek chat completion into the unified agent shape.

    Handles:
      - ``message.tool_calls`` (native function calling)
      - ``message.content`` as a string or list of parts
      - ``message.reasoning_content`` (DeepSeek thinking) as a fallback
    """
    if "choices" not in raw or not raw["choices"]:
        raise ProviderError("模型接口没有返回 choices")
    message = raw["choices"][0].get("message") or {}
    content = _extract_content(message)
    tool_calls = _extract_tool_calls(message)
    if not content and not tool_calls:
        raise ProviderError("模型接口返回了空消息且没有工具调用")
    return {"content": content, "tool_calls": tool_calls, "raw": raw}


def _extract_content(message: dict[str, Any]) -> str | None:
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") in {"text", "output_text"}:
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
        if parts:
            return "\n".join(parts)
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning
    return None


def _extract_tool_calls(message: dict[str, Any]) -> list[dict[str, Any]]:
    raw_calls = message.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    calls: list[dict[str, Any]] = []
    for index, item in enumerate(raw_calls):
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = function.get("name")
        if not isinstance(name, str) or not name:
            continue
        arguments_raw = function.get("arguments", "{}")
        if isinstance(arguments_raw, dict):
            arguments: dict[str, Any] = arguments_raw
        elif isinstance(arguments_raw, str):
            try:
                parsed = json.loads(arguments_raw)
                arguments = parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                arguments = {}
        else:
            arguments = {}
        call_id = item.get("id") or f"call_{index}"
        calls.append({"id": str(call_id), "name": name, "arguments": arguments})
    return calls


def _safe_read(error: HTTPError) -> str:
    try:
        return error.read().decode("utf-8", errors="replace")[:500]
    except Exception:
        return f"HTTP {error.code}"
