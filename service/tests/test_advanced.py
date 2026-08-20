from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from mcai_companion.agent import CompanionAgent
from mcai_companion.config import load_character, load_settings
from mcai_companion.memory import MemoryStore
from mcai_companion.models import GameContext
from mcai_companion.providers.base import ChatProvider
from mcai_companion.providers.mock import MockProvider
from mcai_companion.tools import default_registry


class PlannedProvider(ChatProvider):
    """Stand-in for an LLM that calls sort_inventory and explains a 2-step plan."""

    def complete(self, messages, *, tools=None, tool_choice=None):
        return {
            "content": "我分两步做：先整理背包，再把物资存进箱子。",
            "tool_calls": [{
                "id": "call_0", "name": "sort_inventory", "arguments": {},
            }],
            "raw": {},
        }


class BrokenProvider(ChatProvider):
    def complete(self, messages, *, tools=None, tool_choice=None):
        return []  # type: ignore[return-value]


class AdvancedAgentTests(unittest.TestCase):
    def _agent(self, directory: str, provider: ChatProvider) -> CompanionAgent:
        settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
        return CompanionAgent(
            settings, load_character(settings.character_path), provider,
            MemoryStore(settings.database), default_registry(),
        )

    def test_natural_language_grounds_food_farm_sleep_and_container(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, MockProvider())
            food, _ = agent.decide(GameContext(
                message="你受伤了，吃点东西",
                world={"inventory": [{"slot": 2, "item": "minecraft:bread", "count": 2, "food": True}]},
            ))
            self.assertIn("consume_item", {action.type for action in food.actions})

            farm, _ = agent.decide(GameContext(
                message="把成熟的小麦收割并补种",
                world={"nearby_farm_blocks": [{"x": 1, "y": 64, "z": 2, "mature": True}]},
            ))
            farm_action = next(action for action in farm.actions if action.type == "farm_block")
            self.assertEqual(1, farm_action.args.get("x"))
            self.assertEqual(64, farm_action.args.get("y"))
            self.assertEqual(2, farm_action.args.get("z"))

            sleep, _ = agent.decide(GameContext(
                message="去床上睡觉",
                world={"nearby_beds": [{"x": 3, "y": 64, "z": 4}]},
            ))
            self.assertIn("sleep_nearby", {action.type for action in sleep.actions})

            deposit, _ = agent.decide(GameContext(
                message="把东西放进箱子",
                world={
                    "inventory": [{"slot": 0, "item": "minecraft:cobblestone", "count": 12}],
                    "nearby_containers": [{"x": 5, "y": 64, "z": 5, "slots": []}],
                },
            ))
            action = next(action for action in deposit.actions if action.type == "begin_skill")
            self.assertEqual("store", action.args["kind"])

    def test_invalid_provider_shape_still_returns_visible_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, BrokenProvider())
            decision, _ = agent.decide(GameContext(message="你还在吗"))
            self.assertTrue(decision.reply)
            self.assertIn("我还在", decision.reply)


if __name__ == "__main__":
    unittest.main()
