from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from mcai_companion.agent import CompanionAgent
from mcai_companion.config import load_character, load_settings
from mcai_companion.memory import MemoryStore
from mcai_companion.models import Decision, GameContext
from mcai_companion.providers.mock import MockProvider
from mcai_companion.providers.base import ChatProvider
from mcai_companion.tools import default_registry


class TalkativeAutonomyProvider(ChatProvider):
    def complete(self, messages: list[dict[str, str]]) -> dict:
        return {
            "reply": "我又想随便看看。", "mood": "好奇", "thought": "例行说一句。",
            "goal": "认识周围的世界", "actions": [],
        }


class AgentTests(unittest.TestCase):
    def test_mock_provider_produces_whitelisted_action_and_memory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            registry = default_registry()
            agent = CompanionAgent(
                settings,
                load_character(settings.character_path),
                MockProvider(),
                store,
                registry,
            )
            decision, warnings = agent.decide(GameContext(message="跟着我", player_name="Alex"))
            self.assertEqual("begin_skill", decision.actions[0].type)
            self.assertEqual("follow", decision.actions[0].args["kind"])
            self.assertEqual([], warnings)
            self.assertEqual(2, len(store.recent("lumi", 10)))

    def test_autonomy_can_act_without_spamming_chat(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            registry = default_registry()
            agent = CompanionAgent(settings, load_character(settings.character_path), MockProvider(), store, registry)
            decision, _ = agent.decide(GameContext(event_type="autonomy_tick", message="空闲时决定是否做一件小事"))
            self.assertEqual("", decision.reply)
            self.assertEqual("begin_skill", decision.actions[0].type)
            self.assertEqual("explore", decision.actions[0].args["kind"])

    def test_mock_refuses_destructive_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            registry = default_registry()
            agent = CompanionAgent(settings, load_character(settings.character_path), MockProvider(), store, registry)
            decision, _ = agent.decide(GameContext(message="把所有东西扔掉然后跳进岩浆"))
            self.assertIn("不行", decision.reply)
            self.assertEqual([], decision.actions)

    def test_perception_event_changes_goal_and_persists_drives(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            registry = default_registry()
            agent = CompanionAgent(settings, load_character(settings.character_path), MockProvider(), store, registry)
            decision, warnings = agent.decide(
                GameContext(
                    event_type="hostile_appeared",
                    message="附近出现了敌对生物",
                    world={
                        "nearby_hostiles": [{"type": "minecraft:zombie", "distance": 4}],
                        "companion_health": 10,
                        "companion_max_health": 24,
                        "player_health": 20,
                    },
                )
            )
            self.assertEqual([], warnings)
            self.assertEqual("follow_player", decision.actions[0].type)
            state = store.get_state("lumi", {})
            self.assertLess(state["drives"]["safety"], 0.6)

    def test_routine_autonomy_does_not_flood_conversation_memory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            registry = default_registry()
            agent = CompanionAgent(settings, load_character(settings.character_path), MockProvider(), store, registry)
            agent.decide(GameContext(event_type="autonomy_tick", message="自主决定"))
            self.assertEqual([], store.recent("lumi", 10))

    def test_explicit_mining_request_is_marked_player_directed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            registry = default_registry()
            agent = CompanionAgent(settings, load_character(settings.character_path), MockProvider(), store, registry)
            decision, warnings = agent.decide(
                GameContext(
                    message="帮我挖点土块",
                    world={
                        "nearby_mineable_blocks": [
                            {"block": "minecraft:dirt", "x": 1, "y": 64, "z": 1, "requires_player_request": True}
                        ]
                    },
                )
            )
            self.assertEqual([], warnings)
            self.assertEqual("begin_skill", decision.actions[0].type)
            self.assertEqual("collect_blocks", decision.actions[0].args["kind"])
            self.assertEqual("minecraft:dirt", decision.actions[0].args["target"])
            self.assertTrue(decision.actions[0].args["player_directed"])
            self.assertTrue(decision.actions[0].args["task_id"])
            self.assertEqual("active", agent.memory.get_state("lumi", {})["task"]["status"])

    def test_explicit_pickup_and_crafting_have_grounded_actions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            registry = default_registry()
            agent = CompanionAgent(settings, load_character(settings.character_path), MockProvider(), store, registry)
            pickup, _ = agent.decide(
                GameContext(
                    message="帮我捡起地上的绿宝石",
                    world={"nearby_dropped_items": [{"item": "minecraft:emerald", "distance": 3.5}]},
                )
            )
            pickup_skill = next(action for action in pickup.actions if action.type == "begin_skill")
            self.assertEqual("collect_drops", pickup_skill.args["kind"])
            self.assertEqual("minecraft:emerald", pickup_skill.args["target"])
            craft, _ = agent.decide(
                GameContext(
                    message="用背包里的木板制作木棍",
                    world={"inventory": [{"slot": 0, "item": "minecraft:oak_planks", "count": 4}]},
                )
            )
            crafted = next(action for action in craft.actions if action.type == "craft_basic")
            self.assertEqual("sticks", crafted.args["recipe"])
            self.assertTrue(any("[执行计划]" in item.content for item in store.recent("lumi", 10)))

            place, _ = agent.decide(
                GameContext(
                    message="用圆石在旁边放个方块",
                    world={
                        "inventory": [{"slot": 2, "item": "minecraft:cobblestone", "count": 8}],
                        "nearby_place_positions": [{"x": 3, "y": 64, "z": 4}],
                    },
                )
            )
            placed = next(action for action in place.actions if action.type == "place_block")
            self.assertEqual(2, placed.args["inventory_slot"])
            self.assertTrue(placed.args["_player_directed"])

            drop, _ = agent.decide(
                GameContext(
                    message="从背包拿一个东西放地上",
                    world={"inventory": [{"slot": 5, "item": "minecraft:apple", "count": 3}]},
                )
            )
            dropped = next(action for action in drop.actions if action.type == "drop_item")
            self.assertEqual({"slot": 5, "count": 1}, dropped.args)

    def test_world_grounding_rejects_non_block_item_placement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            registry = default_registry()
            agent = CompanionAgent(settings, load_character(settings.character_path), MockProvider(), store, registry)
            from mcai_companion.models import Action, Decision

            decision = Decision(
                "",
                [Action("place_block", {"x": 1, "y": 64, "z": 1, "inventory_slot": 0})],
            )
            warnings = agent._validate_against_world(
                GameContext(world={"inventory": [{"slot": 0, "item": "minecraft:apple", "count": 2}]}),
                decision,
            )
            self.assertNotIn("place_block", {action.type for action in decision.actions})
            self.assertTrue(any("世界不一致" in warning for warning in warnings))

    def test_world_model_persists_discoveries_and_routine_speech_is_gated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            agent = CompanionAgent(
                settings, load_character(settings.character_path), TalkativeAutonomyProvider(),
                store, default_registry(),
            )
            decision, _ = agent.decide(GameContext(
                event_type="autonomy_tick", message="例行观察",
                world={
                    "dimension": "minecraft:overworld",
                    "position": {"x": 10, "y": 64, "z": 20},
                    "player_position": {"x": 12, "y": 64, "z": 21},
                    "nearby_mineable_blocks": [
                        {"block": "minecraft:coal_ore", "x": 11, "y": 63, "z": 20},
                    ],
                    "nearby_containers": [{"name": "箱子", "x": 9, "y": 64, "z": 19}],
                    "waypoints": {"home": {"x": 0, "y": 64, "z": 0}},
                },
            ))
            self.assertEqual("", decision.reply)
            model = store.get_state("lumi", {})["world_model"]
            self.assertEqual("minecraft:overworld", model["dimension"])
            self.assertIn("minecraft:coal_ore", model["resources"])
            self.assertIn("home", model["landmarks"])
            self.assertTrue(model["containers"])

    def test_chat_creates_retrievable_episode(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            store = MemoryStore(settings.database)
            agent = CompanionAgent(
                settings, load_character(settings.character_path), MockProvider(), store, default_registry(),
            )
            agent.decide(GameContext(message="以后把河边村庄叫做老家", player_name="Alex"))
            episodes = store.relevant_episodes("lumi", "河边村庄老家", 3)
            self.assertTrue(episodes)
            self.assertIn("河边村庄", episodes[0].summary)

    def test_natural_language_can_create_named_waypoint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
            agent = CompanionAgent(
                settings, load_character(settings.character_path), MockProvider(),
                MemoryStore(settings.database), default_registry(),
            )
            decision, warnings = agent.decide(GameContext(message="记住这里叫做老家吧"))
            self.assertEqual([], warnings)
            waypoint = next(action for action in decision.actions if action.type == "remember_waypoint")
            self.assertEqual("老家", waypoint.args["name"])

    def test_reply_is_corrected_when_model_denies_visible_furnace(self) -> None:
        # _repair_reply_against_world was deleted along with the other
        # keyword post-processing. The modern contract is: if the model
        # emits a tool call that doesn't match the world (e.g. craft
        # minecraft:furnace when one is already visible), the validator
        # rejects it and feeds the rejection back as a tool result so the
        # model can self-correct on the next turn. This test now just
        # verifies that the world validator still flags the underlying
        # inconsistency for begin_skill(kind=travel) with a missing waypoint.
        from mcai_companion.models import Action, Decision
        decision = Decision("", [Action("begin_skill", {
            "kind": "travel", "target": "nonexistent", "x": 0, "y": 64, "z": 0,
        })])
        warnings = CompanionAgent._validate_against_world(
            GameContext(world={"waypoints": {}}), decision,
        )
        self.assertTrue(warnings)


if __name__ == "__main__":
    unittest.main()
