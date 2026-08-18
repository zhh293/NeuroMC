from __future__ import annotations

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
from mcai_companion.tools import default_registry


class PassiveProvider(ChatProvider):
    def complete(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        return {
            "reply": "",
            "mood": "好奇",
            "thought": "先观察。",
            "goal": "认识周围的世界",
            "actions": [{"type": "wander_nearby", "args": {"radius": 5}}],
        }


class BuildingProvider(ChatProvider):
    def complete(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        return {
            "reply": "",
            "mood": "专注",
            "thought": "在这里放一块。",
            "goal": "搭个标记",
            "actions": [
                {"type": "place_block", "args": {"x": 1, "y": 64, "z": 1, "inventory_slot": 0}}
            ],
        }


class AutonomyTests(unittest.TestCase):
    def _agent(self, directory: str, provider: ChatProvider, **changes: Any) -> CompanionAgent:
        settings = replace(
            load_settings(),
            database=Path(directory) / "memory.sqlite3",
            **changes,
        )
        return CompanionAgent(
            settings,
            load_character(settings.character_path),
            provider,
            MemoryStore(settings.database),
            default_registry(),
        )

    def test_autonomous_turn_prefers_dropped_item_over_aimless_wandering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, PassiveProvider())
            decision, warnings = agent.decide(
                GameContext(
                    event_type="autonomy_tick",
                    world={"nearby_dropped_items": [{"item": "minecraft:emerald", "distance": 3}]},
                )
            )
            self.assertEqual(["begin_skill"], [action.type for action in decision.actions])
            self.assertEqual("collect_drops", decision.actions[0].args["kind"])
            self.assertEqual("收好附近掉落物", decision.goal)
            self.assertTrue(any("自主意图兜底" in warning for warning in warnings))

    def test_autonomous_turn_can_mine_terrain_without_player_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, PassiveProvider())
            decision, _ = agent.decide(
                GameContext(
                    event_type="autonomy_tick",
                    world={
                        "nearby_mineable_blocks": [
                            {"block": "minecraft:dirt", "x": 1, "y": 64, "z": 1, "requires_player_request": True},
                            {"block": "minecraft:oak_log", "x": 2, "y": 64, "z": 2, "requires_player_request": False},
                        ]
                    },
                )
            )
            mined = next(action for action in decision.actions if action.type == "begin_skill")
            self.assertEqual("collect_blocks", mined.args["kind"])
            self.assertEqual("minecraft:dirt", mined.args["target"])
            self.assertFalse(mined.args["player_directed"])

    def test_autonomous_turn_crafts_a_useful_missing_item(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, PassiveProvider())
            decision, _ = agent.decide(
                GameContext(
                    event_type="autonomy_tick",
                    world={"inventory": [{"slot": 0, "item": "minecraft:oak_planks", "count": 4}]},
                )
            )
            crafted = next(action for action in decision.actions if action.type == "begin_skill")
            self.assertEqual("craft", crafted.args["kind"])
            self.assertEqual("minecraft:crafting_table", crafted.args["target"])

    def test_autonomous_building_is_blocked_when_permission_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, BuildingProvider(), autonomous_building=False)
            decision, warnings = agent.decide(
                GameContext(
                    event_type="autonomy_tick",
                    world={
                        "inventory": [{"slot": 0, "item": "minecraft:cobblestone", "count": 4}],
                        "nearby_place_positions": [{"x": 1, "y": 64, "z": 1}],
                    },
                )
            )
            self.assertNotIn("place_block", {action.type for action in decision.actions})
            self.assertTrue(any("自主权限未开放" in warning for warning in warnings))

    def test_legacy_task_without_identity_no_longer_blocks_autonomy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, PassiveProvider())
            agent.memory.update_state("lumi", task={
                "status": "active", "goal": "旧任务", "steps": ["未知步骤"],
                "id": "", "kind": "",
            })
            decision, warnings = agent.decide(GameContext(event_type="autonomy_tick", world={}))
            self.assertIn("begin_skill", {action.type for action in decision.actions})
            self.assertTrue(any("旧版任务" in warning for warning in warnings))

    def test_bored_companion_can_revisit_a_remembered_landmark(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, PassiveProvider())
            agent.memory.update_state("lumi", mind={"boredom": 0.95})
            decision, _ = agent.decide(GameContext(
                event_type="autonomy_tick",
                world={"waypoints": {"home": {"x": 30, "y": 64, "z": 30}}},
            ))
            skill = next(action for action in decision.actions if action.type == "begin_skill")
            self.assertEqual("travel", skill.args["kind"])
            self.assertEqual("home", skill.args["target"])


if __name__ == "__main__":
    unittest.main()
