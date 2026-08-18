from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from urllib.request import Request, urlopen

from mcai_companion.agent import CompanionAgent
from mcai_companion.api import CompanionServer, serve_in_thread
from mcai_companion.config import load_character, load_settings
from mcai_companion.memory import MemoryStore
from mcai_companion.providers.mock import MockProvider
from mcai_companion.tools import default_registry


class ApiTests(unittest.TestCase):
    def test_health_chat_and_action_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(
                load_settings(),
                host="127.0.0.1",
                port=0,
                database=Path(directory) / "memory.sqlite3",
            )
            registry = default_registry()
            agent = CompanionAgent(
                settings,
                load_character(settings.character_path),
                MockProvider(),
                MemoryStore(settings.database),
                registry,
            )
            server = CompanionServer(settings, agent, registry)
            thread = serve_in_thread(server)
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                with urlopen(f"{base}/health", timeout=3) as response:
                    self.assertEqual("ok", json.load(response)["status"])
                with urlopen(f"{base}/v1/actions", timeout=3) as response:
                    action_names = {item["name"] for item in json.load(response)["actions"]}
                    self.assertIn("equip", action_names)
                    self.assertIn("wander_nearby", action_names)
                with urlopen(f"{base}/v1/config", timeout=3) as response:
                    public_config = json.load(response)
                    self.assertNotIn("api_key", public_config["provider"])
                    self.assertNotIn("shared_token", public_config["server"])
                with urlopen(f"{base}/v1/state?companion_id=lumi", timeout=3) as response:
                    self.assertEqual("平静", json.load(response)["state"]["mood"])
                body = json.dumps({"message": "跟着我", "player_name": "Alex"}, ensure_ascii=False).encode("utf-8")
                request = Request(
                    f"{base}/v1/chat",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(request, timeout=3) as response:
                    payload = json.load(response)
                self.assertEqual(1, payload["protocol_version"])
                self.assertEqual("begin_skill", payload["actions"][0]["type"])
                self.assertEqual("follow", payload["actions"][0]["args"]["kind"])
                result_body = json.dumps(
                    {
                        "companion_id": "lumi",
                        "message": "pick_up_nearby 成功：捡起 3 个物品",
                        "request_id": "result-test",
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                result_request = Request(
                    f"{base}/v1/results",
                    data=result_body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(result_request, timeout=3) as response:
                    self.assertTrue(json.load(response)["accepted"])
                completed_body = json.dumps(
                    {
                        "companion_id": "lumi",
                        "message": json.dumps({
                            "task_id": payload["actions"][0]["args"]["task_id"],
                            "kind": "follow", "status": "completed",
                            "progress": 1, "target_count": 1, "detail": "跟随任务完成",
                        }, ensure_ascii=False),
                        "world": {},
                        "request_id": "completed-test",
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                completed_request = Request(
                    f"{base}/v1/results", data=completed_body,
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                with urlopen(completed_request, timeout=3) as response:
                    completed_response = json.load(response)
                self.assertTrue(completed_response["accepted"])
                self.assertEqual(1, completed_response["protocol_version"])
                self.assertTrue(completed_response["reply"])
                recent = agent.memory.recent("lumi", 10)
                self.assertTrue(any("[游戏执行结果]" in item.content for item in recent))
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)

    def test_failed_skill_returns_automatic_recovery_action_instead_of_final_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings = replace(
                load_settings(), host="127.0.0.1", port=0,
                database=Path(directory) / "memory.sqlite3",
            )
            registry = default_registry()
            memory = MemoryStore(settings.database)
            agent = CompanionAgent(
                settings, load_character(settings.character_path), MockProvider(), memory, registry,
            )
            memory.update_state("recover", task={
                "id": "recover-task", "goal": "完成铁镐", "source": "player",
                "status": "running", "kind": "smelt", "target": "iron",
                "parameters": {"kind": "smelt", "target": "iron", "count": 3, "radius": 24},
                "queue": [{"kind": "craft", "target": "minecraft:iron_pickaxe", "count": 1, "radius": 8}],
                "steps": ["熔炼铁锭", "制作铁镐"], "step_index": 0,
                "progress": 0, "target_count": 3, "attempts": 0,
                "history": [], "recovery_counts": {},
            })
            server = CompanionServer(settings, agent, registry)
            thread = serve_in_thread(server)
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                body = json.dumps({
                    "companion_id": "recover", "player_name": "Alex",
                    "message": json.dumps({
                        "task_id": "recover-task", "kind": "smelt", "status": "failed",
                        "progress": 0, "target_count": 3,
                        "detail": "搜索范围内没有找到熔炉、高炉或烟熏炉",
                    }, ensure_ascii=False),
                    "world": {
                        "inventory": [
                            {"item": "minecraft:cobblestone", "count": 8},
                            {"item": "minecraft:oak_planks", "count": 4},
                        ],
                        "equipment": {"mainhand": {"item": "minecraft:stone_pickaxe", "count": 1}},
                        "nearby_crafting_tables": [{"x": 1, "y": 64, "z": 1}],
                        "nearby_furnaces": [],
                    },
                }, ensure_ascii=False).encode("utf-8")
                request = Request(
                    f"{base}/v1/results", data=body,
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                with urlopen(request, timeout=3) as response:
                    payload = json.load(response)
                self.assertEqual(1, payload["protocol_version"])
                recovery = next(action for action in payload["actions"] if action["type"] == "begin_skill")
                self.assertEqual("recover-task", recovery["args"]["task_id"])
                self.assertEqual(("craft", "minecraft:furnace"), (
                    recovery["args"]["kind"], recovery["args"]["target"],
                ))
                self.assertTrue(any("补救步骤" in warning for warning in payload["warnings"]))
                self.assertEqual("active", memory.get_state("recover", {})["task"]["status"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
