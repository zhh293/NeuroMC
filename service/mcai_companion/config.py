from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _resolve(root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


@dataclass(frozen=True, slots=True)
class Settings:
    root: Path
    host: str
    port: int
    request_timeout_seconds: int
    shared_token: str
    provider_name: str
    api_base: str
    api_key: str
    model: str
    temperature: float
    max_tokens: int
    database: Path
    recent_message_limit: int
    relevant_memory_limit: int
    character_path: Path
    max_actions_per_turn: int
    autonomy_enabled: bool
    autonomy_interval_seconds: int
    initiative_level: float
    autonomous_gathering: bool
    autonomous_crafting: bool
    autonomous_combat: bool
    autonomous_building: bool
    allowed_actions: frozenset[str]


def load_settings(config_path: Path | None = None) -> Settings:
    root = ROOT
    load_dotenv(root / ".env")
    path = config_path or root / "config" / "companion.toml"
    with path.open("rb") as handle:
        raw: dict[str, Any] = tomllib.load(handle)
    server = raw.get("server", {})
    provider = raw.get("provider", {})
    memory = raw.get("memory", {})
    agent = raw.get("agent", {})
    game = raw.get("game", {})
    return Settings(
        root=root,
        host=str(server.get("host", "127.0.0.1")),
        port=int(os.getenv("MCAI_PORT", server.get("port", 8765))),
        request_timeout_seconds=int(server.get("request_timeout_seconds", 45)),
        shared_token=os.getenv("MCAI_SHARED_TOKEN", str(server.get("shared_token", ""))),
        provider_name=os.getenv("MCAI_PROVIDER", str(provider.get("name", "mock"))),
        api_base=os.getenv("MCAI_API_BASE", str(provider.get("api_base", ""))).rstrip("/"),
        api_key=os.getenv("MCAI_API_KEY", ""),
        model=os.getenv("MCAI_MODEL", str(provider.get("model", ""))),
        temperature=float(provider.get("temperature", 0.75)),
        max_tokens=int(provider.get("max_tokens", 800)),
        database=_resolve(root, str(memory.get("database", "data/memory.sqlite3"))),
        recent_message_limit=int(memory.get("recent_message_limit", 16)),
        relevant_memory_limit=int(memory.get("relevant_memory_limit", 6)),
        character_path=_resolve(root, os.getenv("MCAI_CHARACTER", str(agent.get("character", "characters/lumi.toml")))),
        max_actions_per_turn=int(agent.get("max_actions_per_turn", 4)),
        autonomy_enabled=bool(agent.get("autonomy_enabled", True)),
        autonomy_interval_seconds=int(agent.get("autonomy_interval_seconds", 15)),
        initiative_level=min(1.0, max(0.0, float(agent.get("initiative_level", 0.75)))),
        autonomous_gathering=bool(agent.get("autonomous_gathering", True)),
        autonomous_crafting=bool(agent.get("autonomous_crafting", True)),
        autonomous_combat=bool(agent.get("autonomous_combat", True)),
        autonomous_building=bool(agent.get("autonomous_building", False)),
        allowed_actions=frozenset(str(item) for item in game.get("allowed_actions", [])),
    )


def load_character(path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def public_settings(settings: Settings) -> dict[str, Any]:
    return {
        "server": {"host": settings.host, "port": settings.port},
        "provider": {
            "name": settings.provider_name,
            "api_base": settings.api_base,
            "model": settings.model,
            "configured": settings.provider_name == "mock" or bool(settings.api_key),
        },
        "agent": {
            "autonomy_enabled": settings.autonomy_enabled,
            "autonomy_interval_seconds": settings.autonomy_interval_seconds,
            "max_actions_per_turn": settings.max_actions_per_turn,
            "initiative_level": settings.initiative_level,
            "autonomous_permissions": {
                "gathering": settings.autonomous_gathering,
                "crafting": settings.autonomous_crafting,
                "combat": settings.autonomous_combat,
                "building": settings.autonomous_building,
            },
        },
        "allowed_actions": sorted(settings.allowed_actions),
    }
