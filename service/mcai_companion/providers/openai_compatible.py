from __future__ import annotations

import json
import ast
import re
from typing import Any
from urllib.error import HTTPError, URLError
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

    def complete(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        last_error: Exception | None = None
        malformed_content = ""
        for json_mode in (True, False):
            try:
                raw = self._post(messages, json_mode=json_mode)
            except HTTPError as error:
                last_error = error
                if json_mode and error.code in {400, 422}:
                    error.close()
                    continue
                detail = error.read().decode("utf-8", errors="replace")[:500]
                raise ProviderError(f"模型接口返回 HTTP {error.code}: {detail}") from error
            except (URLError, TimeoutError, json.JSONDecodeError) as error:
                last_error = error
                if json_mode:
                    continue
                raise ProviderError(f"无法调用模型接口：{error}") from error
            try:
                content = extract_message_content(raw)
                malformed_content = content
                return parse_json_content(content)
            except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
                last_error = error
                if json_mode:
                    continue
        if malformed_content:
            repair_messages = [
                *messages[-3:],
                {"role": "assistant", "content": malformed_content[:6000]},
                {
                    "role": "user",
                    "content": (
                        "上一条内容不是有效决策 JSON。只修复格式，不解释，不使用 Markdown。"
                        "必须返回对象，至少包含 reply 字符串和 actions 数组。"
                    ),
                },
            ]
            try:
                repaired = self._post(repair_messages, json_mode=True)
                return parse_json_content(extract_message_content(repaired))
            except (HTTPError, URLError, TimeoutError, KeyError, IndexError, TypeError, json.JSONDecodeError):
                pass
            # Never turn a model formatting mistake into a silent game turn.
            return {
                "reply": plain_text_fallback(malformed_content),
                "mood": "困惑",
                "thought": "刚才的决策格式损坏，先保持安全并继续对话。",
                "goal": "重新确认当前任务",
                "actions": [],
            }
        raise ProviderError(f"模型接口没有返回可用内容：{last_error or '空响应'}") from last_error

    def _post(self, messages: list[dict[str, str]], *, json_mode: bool) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
            "max_tokens": self._max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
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


def parse_json_content(content: Any) -> dict[str, Any]:
    if not isinstance(content, str):
        raise json.JSONDecodeError("content is not text", "", 0)
    text = content.strip()
    if text.startswith("```"):
        first_line_end = text.find("\n")
        if first_line_end >= 0:
            text = text[first_line_end + 1 :]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3].rstrip()
    candidates = [text]
    balanced = first_balanced_object(text)
    if balanced and balanced != text:
        candidates.append(balanced)
    parsed: Any = None
    error: json.JSONDecodeError | None = None
    for candidate in candidates:
        for repaired in (candidate, repair_common_json(candidate)):
            try:
                parsed = json.loads(repaired)
                break
            except json.JSONDecodeError as caught:
                error = caught
        if parsed is not None:
            break
        try:
            literal = ast.literal_eval(candidate)
            if isinstance(literal, dict):
                parsed = literal
                break
        except (SyntaxError, ValueError):
            pass
    if parsed is None:
        raise error or json.JSONDecodeError("no JSON object found", text, 0)
    if not isinstance(parsed, dict):
        raise json.JSONDecodeError("decision is not an object", text, 0)
    return parsed


def extract_message_content(raw: dict[str, Any]) -> str:
    message = raw["choices"][0]["message"]
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content
    if isinstance(content, list):
        parts = [
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict) and item.get("type") in {"text", "output_text"}
        ]
        joined = "\n".join(part for part in parts if part.strip())
        if joined:
            return joined
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning
    raise json.JSONDecodeError("model message content is empty", "", 0)


def first_balanced_object(text: str) -> str | None:
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    quoted = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def repair_common_json(text: str) -> str:
    repaired = text.replace("“", '"').replace("”", '"').replace("：", ":")
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    return repaired


def plain_text_fallback(content: str) -> str:
    text = re.sub(r"```(?:json)?", "", content, flags=re.IGNORECASE).strip()
    text = re.sub(r"[{}\[\]\"]", "", text)
    text = " ".join(text.split())[:300]
    return text or "我刚才没组织好思路，但我还在。你可以继续说，我会重新判断。"
