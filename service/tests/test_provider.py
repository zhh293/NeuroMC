from __future__ import annotations

import unittest
import io
import json
from unittest.mock import patch
from urllib.error import HTTPError

from mcai_companion.providers.openai_compatible import OpenAICompatibleProvider, parse_json_content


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
    def test_json_fence_is_tolerated(self) -> None:
        parsed = parse_json_content('```json\n{"reply":"你好","actions":[]}\n```')
        self.assertEqual("你好", parsed["reply"])

    def test_small_preamble_is_tolerated(self) -> None:
        parsed = parse_json_content('Decision:\n{"reply":"ok","actions":[]}')
        self.assertEqual("ok", parsed["reply"])

    def test_trailing_comma_and_smart_punctuation_are_repaired(self) -> None:
        parsed = parse_json_content('说明：{“reply”：“收到”,“actions”：[],}')
        self.assertEqual("收到", parsed["reply"])

    def test_python_style_dictionary_is_tolerated(self) -> None:
        parsed = parse_json_content("{'reply': '收到', 'actions': []}")
        self.assertEqual("收到", parsed["reply"])

    def test_balanced_object_ignores_text_after_json(self) -> None:
        parsed = parse_json_content('{"reply":"收到","actions":[]} 后续解释 {坏掉')
        self.assertEqual("收到", parsed["reply"])

    def test_provider_retries_without_json_mode_for_compatible_endpoints(self) -> None:
        provider = OpenAICompatibleProvider(
            api_base="http://example.test/v1",
            api_key="secret",
            model="model",
            timeout=3,
            temperature=0.5,
            max_tokens=100,
        )
        first_error = HTTPError("http://example.test", 400, "unsupported", {}, io.BytesIO(b"unsupported"))
        success = _Response({"choices": [{"message": {"content": '{"reply":"ok","actions":[]}'}}]})
        with patch("mcai_companion.providers.openai_compatible.urlopen", side_effect=[first_error, success]) as mocked:
            result = provider.complete([{"role": "user", "content": "hi"}])
        self.assertEqual("ok", result["reply"])
        first_body = json.loads(mocked.call_args_list[0].args[0].data)
        second_body = json.loads(mocked.call_args_list[1].args[0].data)
        self.assertIn("response_format", first_body)
        self.assertNotIn("response_format", second_body)

    def test_provider_retries_when_json_mode_returns_empty_content(self) -> None:
        provider = OpenAICompatibleProvider(
            api_base="http://example.test/v1",
            api_key="secret",
            model="model",
            timeout=3,
            temperature=0.5,
            max_tokens=100,
        )
        empty = _Response({"choices": [{"message": {"content": ""}}]})
        success = _Response({"choices": [{"message": {"content": '{"reply":"ok","actions":[]}'}}]})
        with patch("mcai_companion.providers.openai_compatible.urlopen", side_effect=[empty, success]) as mocked:
            result = provider.complete([{"role": "user", "content": "hi"}])
        self.assertEqual("ok", result["reply"])
        self.assertEqual(2, mocked.call_count)

    def test_malformed_model_output_is_repaired_by_a_third_request(self) -> None:
        provider = OpenAICompatibleProvider(
            api_base="http://example.test/v1", api_key="secret", model="model",
            timeout=3, temperature=0.5, max_tokens=100,
        )
        malformed = _Response({"choices": [{"message": {"content": "我决定先看看，但忘了 JSON"}}]})
        repaired = _Response({"choices": [{"message": {"content": '{"reply":"我在","actions":[]}'}}]})
        with patch(
            "mcai_companion.providers.openai_compatible.urlopen",
            side_effect=[malformed, malformed, repaired],
        ) as mocked:
            result = provider.complete([{"role": "user", "content": "hi"}])
        self.assertEqual("我在", result["reply"])
        self.assertEqual(3, mocked.call_count)

    def test_deepseek_v4_uses_realtime_non_thinking_mode(self) -> None:
        provider = OpenAICompatibleProvider(
            api_base="https://api.deepseek.com",
            api_key="secret",
            model="deepseek-v4-flash",
            timeout=3,
            temperature=0.5,
            max_tokens=800,
        )
        success = _Response({"choices": [{"message": {"content": '{"reply":"ok","actions":[]}'}}]})
        with patch("mcai_companion.providers.openai_compatible.urlopen", return_value=success) as mocked:
            provider.complete([{"role": "user", "content": "hi"}])
        body = json.loads(mocked.call_args.args[0].data)
        self.assertEqual({"type": "disabled"}, body["thinking"])


if __name__ == "__main__":
    unittest.main()
