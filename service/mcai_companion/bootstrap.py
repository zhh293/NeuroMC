from __future__ import annotations

from pathlib import Path

from .agent import CompanionAgent
from .api import CompanionServer
from .config import Settings, load_character, load_settings
from .memory import MemoryStore
from .providers import create_provider
from .tools import default_registry


def create_server(config_path: Path | None = None) -> tuple[CompanionServer, Settings]:
    settings = load_settings(config_path)
    character = load_character(settings.character_path)
    registry = default_registry()
    memory = MemoryStore(settings.database)
    provider = create_provider(settings)
    agent = CompanionAgent(settings, character, provider, memory, registry)
    return CompanionServer(settings, agent, registry), settings

