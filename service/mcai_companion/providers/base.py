from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class ProviderError(RuntimeError):
    pass


class ChatProvider(ABC):
    """LLM provider abstraction.

    The agent calls ``complete()`` with the conversation and an optional list of
    OpenAI-shaped tool definitions. The provider returns a dict in the unified
    shape::

        {
            "content": str | None,        # assistant message text (None if only tool_calls)
            "tool_calls": [               # empty list when the model only speaks
                {"id": str, "name": str, "arguments": dict},
                ...
            ],
            "raw": dict                   # original provider payload, for debugging
        }

    Legacy callers that omit ``tools`` still work: providers fall back to a
    plain chat completion and return ``{"content": <text>, "tool_calls": []}``.
    """

    @abstractmethod
    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> dict[str, Any]:
        """Return the unified response shape described above."""
