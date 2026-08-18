from __future__ import annotations

from ..config import Settings
from .base import ChatProvider, ProviderError
from .mock import MockProvider
from .openai_compatible import OpenAICompatibleProvider


def create_provider(settings: Settings) -> ChatProvider:
    if settings.provider_name == "mock":
        return MockProvider()
    if settings.provider_name == "openai_compatible":
        return OpenAICompatibleProvider(
            api_base=settings.api_base,
            api_key=settings.api_key,
            model=settings.model,
            timeout=settings.request_timeout_seconds,
            temperature=settings.temperature,
            max_tokens=settings.max_tokens,
        )
    raise ProviderError(f"未知模型提供方：{settings.provider_name}")

