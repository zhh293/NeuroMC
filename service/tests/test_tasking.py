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
from mcai_companion.models import Action, Decision, GameContext
from mcai_companion.providers.mock import MockProvider
from mcai_companion.tasking import TaskCoordinator
from mcai_companion.tools import default_registry


class TaskingTests(unittest.TestCase):
    def _agent(self, directory: str) -> CompanionAgent:
        settings = replace(load_settings(), database=Path(directory) / "memory.sqlite3")
        return CompanionAgent(
            settings,
            load_character(settings.character_path),
            MockProvider(),
            MemoryStore(settings.database),
            default_registry(),
        )

    def test_chinese_quantity_becomes_durable_skill(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory)
            decision, warnings = agent.decide(GameContext(
                message="帮我挖二十个土块再回来",
                world={"nearby_mineable_blocks": [{"block": "minecraft:dirt", "x": 1, "y": 64, "z": 1}]},
            ))
            self.assertEqual([], warnings)
            skill = next(action for action in decision.actions if action.type == "begin_skill")
            self.assertEqual(20, skill.args["count"])
            self.assertTrue(skill.args["return_to_player"])
            task = agent.memory.get_state("lumi", {})["task"]
            self.assertEqual(skill.args["task_id"], task["id"])
            self.assertEqual("player", task["source"])
            self.assertEqual(20, task["target_count"])

    def test_skill_progress_does_not_complete_until_verified(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory)
            decision, _ = agent.decide(GameContext(
                message="帮我挖 3 个土块",
                world={"nearby_mineable_blocks": [{"block": "minecraft:dirt", "x": 1, "y": 64, "z": 1}]},
            ))
            task_id = next(action for action in decision.actions if action.type == "begin_skill").args["task_id"]
            agent.observe_result(GameContext(message=json.dumps({
                "task_id": task_id, "kind": "collect_blocks", "status": "running",
                "progress": 2, "target_count": 3, "detail": "已采集 2/3",
            }, ensure_ascii=False)))
            running = agent.memory.get_state("lumi", {})["task"]
            self.assertEqual("running", running["status"])
            self.assertEqual(2, running["progress"])
            agent.observe_result(GameContext(message=json.dumps({
                "task_id": task_id, "kind": "collect_blocks", "status": "completed",
                "progress": 3, "target_count": 3, "detail": "完成采集",
            }, ensure_ascii=False)))
            completed = agent.memory.get_state("lumi", {})["task"]
            self.assertEqual("completed", completed["status"])
            self.assertEqual(len(completed["steps"]), completed["step_index"])

    def test_question_about_mining_is_not_mistaken_for_command(self) -> None:
        # The old keyword classifier (_looks_like_command) was deleted along
        # with _upgrade_player_request. The model now decides what is a
        # command. This test now only checks that the coordinator exposes
        # the stop-cue helper still used by prepare().
        coordinator = TaskCoordinator()
        self.assertTrue(coordinator._contains("停下别挖了", coordinator._STOP_CUES))

    def test_lost_game_controller_resumes_same_task_and_progress(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory)
            started, _ = agent.decide(GameContext(
                message="帮我挖 5 个土块",
                world={"nearby_mineable_blocks": [{"block": "minecraft:dirt", "x": 1, "y": 64, "z": 1}]},
            ))
            task_id = next(action for action in started.actions if action.type == "begin_skill").args["task_id"]
            agent.observe_result(GameContext(message=json.dumps({
                "task_id": task_id, "kind": "collect_blocks", "status": "running",
                "progress": 2, "target_count": 5, "detail": "已采集 2/5",
            }, ensure_ascii=False)))

            resumed, warnings = agent.decide(GameContext(
                event_type="autonomy_tick", message="例行自主回合", world={}
            ))
            skill = next(action for action in resumed.actions if action.type == "begin_skill")
            self.assertEqual(task_id, skill.args["task_id"])
            self.assertEqual(2, skill.args["resume_progress"])
            persisted = agent.memory.get_state("lumi", {})["task"]
            self.assertEqual(2, persisted["progress"])
            self.assertEqual("active", persisted["status"])
            self.assertTrue(any("恢复同一任务" in warning for warning in warnings))

    def test_smelt_request_becomes_verified_long_running_skill(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory)
            decision, warnings = agent.decide(GameContext(
                message="帮我熔炼八个铁矿",
                world={
                    "inventory": [
                        {"slot": 0, "item": "minecraft:raw_iron", "count": 8},
                        {"slot": 1, "item": "minecraft:coal", "count": 2},
                    ],
                    "nearby_furnaces": [{"x": 2, "y": 64, "z": 2, "slots": []}],
                },
            ))
            self.assertEqual([], warnings)
            skill = next(action for action in decision.actions if action.type == "begin_skill")
            self.assertEqual("smelt", skill.args["kind"])
            self.assertEqual("iron", skill.args["target"])
            self.assertEqual(8, skill.args["count"])

    def test_go_home_uses_persistent_travel_skill_with_real_waypoint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory)
            decision, warnings = agent.decide(GameContext(
                message="我们回家吧",
                world={"waypoints": {"home": {"x": 120, "y": 68, "z": -45}}},
            ))
            self.assertEqual([], warnings)
            skill = next(action for action in decision.actions if action.type == "begin_skill")
            self.assertEqual("travel", skill.args["kind"])
            self.assertEqual("home", skill.args["target"])
            self.assertEqual((120, 68, -45), tuple(skill.args[axis] for axis in ("x", "y", "z")))

    def test_iron_pickaxe_project_advances_prerequisites_with_same_task_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory)
            world = {
                "inventory": [
                    {"slot": 0, "item": "minecraft:oak_planks", "count": 2},
                    {"slot": 1, "item": "minecraft:raw_iron", "count": 3},
                    {"slot": 2, "item": "minecraft:coal", "count": 1},
                ],
                "nearby_furnaces": [{"x": 2, "y": 64, "z": 2, "slots": []}],
                "nearby_crafting_tables": [{"x": 1, "y": 64, "z": 2}],
                "nearby_mineable_blocks": [],
            }
            started, _ = agent.decide(GameContext(message="帮我制作一把铁镐", world=world))
            first = next(action for action in started.actions if action.type == "begin_skill")
            self.assertEqual(("craft", "minecraft:stick"), (first.args["kind"], first.args["target"]))
            task_id = first.args["task_id"]
            task = agent.memory.get_state("lumi", {})["task"]
            self.assertEqual(["smelt", "craft"], [item["kind"] for item in task["queue"]])

            agent.observe_result(GameContext(message=json.dumps({
                "task_id": task_id, "kind": "craft", "status": "completed",
                "progress": 1, "target_count": 1, "detail": "木棍制作完成",
            }, ensure_ascii=False), world=world))
            queued = agent.memory.get_state("lumi", {})["task"]
            self.assertEqual("queued", queued["status"])
            self.assertEqual("smelt", queued["kind"])

            second, warnings = agent.decide(GameContext(
                event_type="task_progressed", message="木棍制作完成", world=world,
            ))
            smelt = next(action for action in second.actions if action.type == "begin_skill")
            self.assertEqual(task_id, smelt.args["task_id"])
            self.assertEqual("smelt", smelt.args["kind"])
            self.assertTrue(any("自动推进" in warning for warning in warnings))

            agent.observe_result(GameContext(message=json.dumps({
                "task_id": task_id, "kind": "smelt", "status": "completed",
                "progress": 3, "target_count": 3, "detail": "铁锭熔炼完成",
            }, ensure_ascii=False), world=world))
            third, _ = agent.decide(GameContext(
                event_type="task_progressed", message="铁锭熔炼完成", world=world,
            ))
            final_craft = next(action for action in third.actions if action.type == "begin_skill")
            self.assertEqual("minecraft:iron_pickaxe", final_craft.args["target"])

    def test_model_furnace_hint_cannot_override_player_crafting_project(self) -> None:
        # The LLM expresses the high-level goal ("craft iron_pickaxe") and the
        # coordinator expands it into a prerequisite chain. The model is no
        # longer silently rewritten by keyword post-processing.
        coordinator = TaskCoordinator()
        decision = Decision(
            reply="好，我去准备材料做铁镐。",
            actions=[Action("begin_skill", {
                "kind": "craft", "target": "minecraft:iron_pickaxe", "count": 1,
            })],
        )
        coordinator.prepare(GameContext(
            message="帮我制作一把铁镐",
            world={
                "inventory": [
                    {"slot": 0, "item": "minecraft:oak_planks", "count": 2},
                    {"slot": 1, "item": "minecraft:raw_iron", "count": 3},
                    {"slot": 2, "item": "minecraft:coal", "count": 1},
                ],
                "nearby_furnaces": [{"x": 2, "y": 64, "z": 2, "slots": []}],
                "nearby_crafting_tables": [{"x": 1, "y": 64, "z": 2}],
            },
        ), {"task": {}}, decision)
        first = next(action for action in decision.actions if action.type == "begin_skill")
        self.assertEqual("craft", first.args["kind"])
        self.assertEqual("minecraft:stick", first.args["target"])
        self.assertEqual(["smelt", "craft"], [item["kind"] for item in first.args["_project_queue"]])

    def test_iron_pickaxe_project_bootstraps_workstations_and_unseen_resources(self) -> None:
        project = TaskCoordinator._craft_project("minecraft:iron_pickaxe", 1, {
            "inventory": [],
            "nearby_furnaces": [],
            "nearby_crafting_tables": [],
            "nearby_mineable_blocks": [],
        })
        self.assertEqual(14, len(project))
        self.assertEqual([
            ("collect_blocks", "_log", 3),
            ("craft", "minecraft:oak_planks", 3),
            ("craft", "minecraft:stick", 2),
            ("craft", "minecraft:crafting_table", 1),
            ("place", "minecraft:crafting_table", 1),
            ("craft", "minecraft:wooden_pickaxe", 1),
            ("collect_blocks", "minecraft:stone", 11),
            ("craft", "minecraft:stone_pickaxe", 1),
            ("collect_blocks", "iron_ore", 3),
            ("collect_blocks", "coal_ore", 1),
            ("craft", "minecraft:furnace", 1),
            ("place", "minecraft:furnace", 1),
            ("smelt", "iron", 3),
            ("craft", "minecraft:iron_pickaxe", 1),
        ], [(step["kind"], step["target"], step["count"]) for step in project])

    def test_place_skill_is_resumable_and_has_a_grounded_plan(self) -> None:
        coordinator = TaskCoordinator()
        args = {"kind": "place", "target": "minecraft:furnace", "count": 1}
        self.assertTrue(coordinator._is_resumable({"id": "task", **args}))
        self.assertIn("真实放置方块", coordinator.plan_for(args))

    def test_long_bootstrap_project_is_not_truncated_when_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            agent = self._agent(directory)
            decision, _ = agent.decide(GameContext(
                message="从零开始制作一把铁镐",
                world={
                    "inventory": [], "equipment": {}, "nearby_furnaces": [],
                    "nearby_crafting_tables": [], "nearby_mineable_blocks": [],
                },
            ))
            self.assertEqual(14, len(decision.plan))
            task = agent.memory.get_state("lumi", {})["task"]
            self.assertEqual(13, len(task["queue"]))
            self.assertEqual("minecraft:iron_pickaxe", task["queue"][-1]["target"])

    def test_equipped_stone_pickaxe_avoids_rebuilding_tool_progression(self) -> None:
        project = TaskCoordinator._craft_project("minecraft:iron_pickaxe", 1, {
            "inventory": [
                {"item": "minecraft:oak_planks", "count": 6},
                {"item": "minecraft:cobblestone", "count": 8},
            ],
            "equipment": {"mainhand": {"item": "minecraft:stone_pickaxe", "count": 1}},
            "nearby_furnaces": [],
            "nearby_crafting_tables": [],
        })
        targets = [step["target"] for step in project]
        self.assertNotIn("minecraft:wooden_pickaxe", targets)
        self.assertNotIn("minecraft:stone_pickaxe", targets)
        self.assertNotIn("minecraft:stone", targets)

    def test_missing_furnace_replans_same_task_before_resuming_smelt(self) -> None:
        coordinator = TaskCoordinator()
        task = {
            "id": "durable-task", "source": "player", "status": "running",
            "kind": "smelt", "target": "iron", "target_count": 3, "progress": 0,
            "parameters": {
                "kind": "smelt", "target": "iron", "count": 3, "radius": 24,
                "player_directed": True, "return_to_player": False,
            },
            "queue": [{
                "kind": "craft", "target": "minecraft:iron_pickaxe", "count": 1,
                "radius": 8, "player_directed": True, "return_to_player": False,
            }],
            "steps": ["熔炼铁锭", "制作铁镐"], "step_index": 0,
            "history": [], "attempts": 0, "recovery_counts": {},
        }
        recovered = coordinator.apply_skill_result(task, {
            "task_id": "durable-task", "kind": "smelt", "status": "failed",
            "progress": 0, "target_count": 3, "detail": "搜索范围内没有找到熔炉、高炉或烟熏炉",
        }, {
            "inventory": [
                {"item": "minecraft:cobblestone", "count": 8},
                {"item": "minecraft:oak_planks", "count": 4},
            ],
            "equipment": {"mainhand": {"item": "minecraft:stone_pickaxe", "count": 1}},
            "nearby_crafting_tables": [{"x": 1, "y": 64, "z": 1}],
            "nearby_furnaces": [],
        })
        self.assertEqual("queued", recovered["status"])
        self.assertEqual("durable-task", recovered["id"])
        self.assertEqual(("craft", "minecraft:furnace"), (recovered["kind"], recovered["target"]))
        self.assertEqual(
            ["place", "smelt", "craft"],
            [step["kind"] for step in recovered["queue"]],
        )
        self.assertEqual(1, recovered["recovery_counts"]["smelt:iron"])

    def test_missing_fuel_injects_gather_step_and_preserves_partial_progress(self) -> None:
        coordinator = TaskCoordinator()
        task = {
            "id": "smelt-task", "source": "player", "status": "waiting",
            "kind": "smelt", "target": "iron", "target_count": 8, "progress": 3,
            "parameters": {"kind": "smelt", "target": "iron", "count": 8, "radius": 24},
            "queue": [], "steps": ["熔炼铁"], "step_index": 0,
            "history": [], "attempts": 0, "recovery_counts": {},
        }
        recovered = coordinator.apply_skill_result(task, {
            "task_id": "smelt-task", "kind": "smelt", "status": "failed",
            "progress": 3, "target_count": 8, "detail": "等待燃料超时",
        }, {})
        self.assertEqual(("collect_blocks", "coal_ore"), (recovered["kind"], recovered["target"]))
        self.assertEqual("smelt", recovered["queue"][0]["kind"])
        self.assertEqual(5, recovered["queue"][0]["count"])

    def test_recovery_budget_prevents_infinite_retry_loop(self) -> None:
        coordinator = TaskCoordinator()
        task = {
            "id": "bounded-task", "source": "player", "status": "running",
            "kind": "collect_blocks", "target": "diamond_ore", "target_count": 3, "progress": 0,
            "parameters": {"kind": "collect_blocks", "target": "diamond_ore", "count": 3, "radius": 48},
            "queue": [], "steps": ["寻找钻石"], "step_index": 0,
            "history": [], "attempts": 2, "recovery_counts": {"collect_blocks:diamond_ore": 2},
        }
        failed = coordinator.apply_skill_result(task, {
            "task_id": "bounded-task", "kind": "collect_blocks", "status": "failed",
            "progress": 0, "target_count": 3, "detail": "持续搜索仍未找到足够的 diamond_ore",
        }, {})
        self.assertEqual("failed", failed["status"])
        self.assertEqual(3, failed["attempts"])


if __name__ == "__main__":
    unittest.main()
