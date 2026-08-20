from __future__ import annotations

import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from mcai_companion.providers.openai_compatible import OpenAICompatibleProvider, parse_response


class _Response:
    def __init__(self, payload: dict):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.payload


class ProviderTests(unittest.TestCase):
    def test_native_tool_call_response_is_parsed(self) -> None:
        raw = {"choices": [{"message": {
            "content": "好，我去挖土。",
            "tool_calls": [{
                "id": "call_0", "type": "function",
                "function": {
                    "name": "begin_skill",
                    "arguments": '{"kind":"collect_blocks","target":"minecraft:dirt","count":8}',
                },
            }],
        }}]}
        result = parse_response(raw)
        self.assertEqual("好，我去挖土。", result["content"])
        self.assertEqual(1, len(result["tool_calls"]))
        call = result["tool_calls"][0]
        self.assertEqual("begin_skill", call["name"])
        self.assertEqual("collect_blocks", call["arguments"]["kind"])
        self.assertEqual(8, call["arguments"]["count"])

    def test_text_only_response_has_empty_tool_calls(self) -> None:
        raw = {"choices": [{"message": {"content": "我在附近看看。"}}]}
        result = parse_response(raw)
        self.assertEqual("我在附近看看。", result["content"])
        self.assertEqual([], result["tool_calls"])

    def test_list_content_parts_are_joined(self) -> None:
        raw = {"choices": [{"message": {"content": [
            {"type": "text", "text": "第一句。"},
            {"type": "output_text", "text": "第二句。"},
        ]}}]}
        result = parse_response(raw)
        self.assertEqual("第一句。\n第二句。", result["content"])

    def test_malformed_tool_arguments_become_empty_dict(self) -> None:
        raw = {"choices": [{"message": {
            "content": "",
            "tool_calls": [{
                "id": "call_0", "type": "function",
                "function": {"name": "move_to", "arguments": "not json"},
            }],
        }}]}
        result = parse_response(raw)
        self.assertEqual({}, result["tool_calls"][0]["arguments"])

    def test_empty_message_with_no_tool_calls_raises(self) -> None:
        with self.assertRaises(Exception):
            parse_response({"choices": [{"message": {"content": ""}}]})

    def test_provider_sends_tools_field_when_called_with_tools(self) -> None:
        provider = OpenAICompatibleProvider(
            api_base="http://example.test/v1", api_key="secret", model="model",
            timeout=3, temperature=0.5, max_tokens=100,
        )
        success = _Response({"choices": [{"message": {"content": "ok"}}]})
        tools = [{"type": "function", "function": {
            "name": "say", "description": "say", "parameters": {"type": "object"},
        }}]
        with patch("mcai_companion.providers.openai_compatible.urlopen", return_value=success) as mocked:
            provider.complete([{"role": "user", "content": "hi"}], tools=tools)
        body = json.loads(mocked.call_args.args[0].data)
        self.assertEqual("auto", body["tool_choice"])
        self.assertEqual(tools, body["tools"])

    def test_provider_omits_tools_field_when_called_without_tools(self) -> None:
        provider = OpenAICompatibleProvider(
            api_base="http://example.test/v1", api_key="secret", model="model",
            timeout=3, temperature=0.5, max_tokens=100,
        )
        success = _Response({"choices": [{"message": {"content": "ok"}}]})
        with patch("mcai_companion.providers.openai_compatible.urlopen", return_value=success) as mocked:
            provider.complete([{"role": "user", "content": "hi"}])
        body = json.loads(mocked.call_args.args[0].data)
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)

    def test_provider_retries_without_tools_on_400(self) -> None:
        provider = OpenAICompatibleProvider(
            api_base="http://example.test/v1", api_key="secret", model="model",
            timeout=3, temperature=0.5, max_tokens=100,
        )
        first_error = HTTPError("http://example.test", 400, "tools unsupported", {}, None)
        success = _Response({"choices": [{"message": {"content": "ok"}}]})
        tools = [{"type": "function", "function": {
            "name": "say", "description": "say", "parameters": {"type": "object"},
        }}]
        with patch("mcai_companion.providers.openai_compatible.urlopen", side_effect=[first_error, success]) as mocked:
            result = provider.complete([{"role": "user", "content": "hi"}], tools=tools)
        self.assertEqual("ok", result["content"])
        first_body = json.loads(mocked.call_args_list[0].args[0].data)
        second_body = json.loads(mocked.call_args_list[1].args[0].data)
        self.assertIn("tools", first_body)
        self.assertNotIn("tools", second_body)

    def test_deepseek_v4_uses_realtime_non_thinking_mode(self) -> None:
        provider = OpenAICompatibleProvider(
            api_base="https://api.deepseek.com",
            api_key="secret",
            model="deepseek-v4-flash",
            timeout=3,
            temperature=0.5,
            max_tokens=800,
        )
        success = _Response({"choices": [{"message": {"content": "ok"}}]})
        with patch("mcai_companion.providers.openai_compatible.urlopen", return_value=success) as mocked:
            provider.complete([{"role": "user", "content": "hi"}])
        body = json.loads(mocked.call_args.args[0].data)
        self.assertEqual({"type": "disabled"}, body["thinking"])


if __name__ == "__main__":
    unittest.main()
