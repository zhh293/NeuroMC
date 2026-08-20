from __future__ import annotations

import json
import re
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


def _parse_user_prompt(user_msg: str) -> tuple[str, dict[str, Any]]:
    parts = user_msg.split("\n[当前游戏观察]\n", 1)
    head = parts[0]
    world: dict[str, Any] = {}
    if len(parts) == 2:
        # The agent appends prose after the JSON; parse only the leading object.
        try:
            decoder = json.JSONDecoder()
            parsed, _ = decoder.raw_decode(parts[1].lstrip())
            if isinstance(parsed, dict):
                world = parsed
        except (json.JSONDecodeError, ValueError):
            pass
    message = re.sub(r"^.*?对你说：", "", head).strip()
    if head.startswith("[事件]"):
        message = head[len("[事件]"):].strip()
    return message, world


class AutonomyProvider(ChatProvider):
    """A stand-in for an LLM that pays attention during autonomy turns.
    Inspects the world snapshot embedded in the user_prompt and picks a
    concrete begin_skill action — exactly what a real LLM would do."""

    def complete(self, messages, *, tools=None, tool_choice=None):
        user_msg = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        _, world = _parse_user_prompt(user_msg)

        dropped = world.get("nearby_dropped_items")
        if isinstance(dropped, list) and dropped:
            return _emit("",
                {"kind": "collect_drops", "target": "minecraft:emerald", "count": 1, "radius": 16})

        mineable = world.get("nearby_mineable_blocks")
        if isinstance(mineable, list) and mineable:
            first = next((b for b in mineable if isinstance(b, dict) and b.get("block")), None)
            if first:
                return _emit("",
                    {"kind": "collect_blocks", "target": str(first["block"]),
                     "count": 4, "radius": 16, "player_directed": False})

        inventory = world.get("inventory") if isinstance(world.get("inventory"), list) else []
        has_planks = any(isinstance(i, dict) and "planks" in str(i.get("item", "")) for i in inventory)
        if has_planks:
            return _emit("",
                {"kind": "craft", "target": "minecraft:crafting_table", "count": 1, "radius": 8,
                 "player_directed": False})

        waypoints = world.get("waypoints") if isinstance(world.get("waypoints"), dict) else {}
        if waypoints:
            name = next(iter(waypoints))
            pos = waypoints[name]
            if isinstance(pos, dict) and all(isinstance(pos.get(a), (int, float)) for a in ("x", "y", "z")):
                return _emit("",
                    {"kind": "travel", "target": name, "count": 1, "radius": 4,
                     "x": pos["x"], "y": pos["y"], "z": pos["z"],
                     "return_to_player": False, "player_directed": False})

        return _emit("", {"kind": "explore", "target": "*", "radius": 16})


class BuildingProvider(ChatProvider):
    def complete(self, messages, *, tools=None, tool_choice=None):
        return _emit("", {"place_block": {
            "x": 1, "y": 64, "z": 1, "inventory_slot": 0,
        }}) if False else {
            "content": "",
            "tool_calls": [{
                "id": "call_0", "name": "place_block",
                "arguments": {"x": 1, "y": 64, "z": 1, "inventory_slot": 0},
            }],
            "raw": {},
        }


def _emit(content: str, skill_args: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": content,
        "tool_calls": [{
            "id": "call_0", "name": "begin_skill", "arguments": skill_args,
        }],
        "raw": {},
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
            agent = self._agent(directory, AutonomyProvider())
            decision, _ = agent.decide(
                GameContext(
                    event_type="autonomy_tick",
                    world={"nearby_dropped_items": [{"item": "minecraft:emerald", "distance": 3}]},
                )
            )
            self.assertEqual(["begin_skill"], [action.type for action in decision.actions])
            self.assertEqual("collect_drops", decision.actions[0].args["kind"])

    def test_autonomous_turn_can_mine_terrain_without_player_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, AutonomyProvider())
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
            agent = self._agent(directory, AutonomyProvider())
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
            agent = self._agent(directory, AutonomyProvider())
            agent.memory.update_state("lumi", task={
                "status": "active", "goal": "旧任务", "steps": ["未知步骤"],
                "id": "", "kind": "",
            })
            decision, warnings = agent.decide(GameContext(event_type="autonomy_tick", world={}))
            self.assertIn("begin_skill", {action.type for action in decision.actions})
            self.assertTrue(any("旧版任务" in warning for warning in warnings))

    def test_bored_companion_can_revisit_a_remembered_landmark(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory, AutonomyProvider())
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
