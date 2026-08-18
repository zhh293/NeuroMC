from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class ProviderError(RuntimeError):
    pass


class ChatProvider(ABC):
    @abstractmethod
    def complete(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        """Return a parsed decision-shaped dictionary."""

