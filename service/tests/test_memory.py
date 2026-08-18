from __future__ import annotations

import tempfile
import unittest
import sqlite3
from pathlib import Path

from mcai_companion.memory import MemoryStore


class MemoryTests(unittest.TestCase):
    def test_legacy_state_is_migrated_with_default_drives(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite3"
            connection = sqlite3.connect(database)
            try:
                connection.execute(
                    "CREATE TABLE companion_state (companion_id TEXT PRIMARY KEY, mood TEXT NOT NULL, "
                    "trust REAL NOT NULL, affection REAL NOT NULL, respect REAL NOT NULL, "
                    "current_goal TEXT NOT NULL, updated_at TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO companion_state VALUES ('lumi', '平静', 0.5, 0.5, 0.5, '探索', '2026-01-01T00:00:00+00:00')"
                )
                connection.commit()
            finally:
                connection.close()
            state = MemoryStore(database).get_state("lumi", {})
            self.assertEqual({"social", "curiosity", "safety", "energy"}, set(state["drives"]))

    def test_memory_and_state_survive_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "memory.sqlite3"
            store = MemoryStore(database)
            store.append("lumi", "user", "我们在樱花树下见过面", importance=0.9)
            state = store.get_state("lumi", {"initial_trust": 0.55})
            self.assertEqual(0.55, state["trust"])
            store.update_state("lumi", mood="开心", trust=0.7)
            store.update_state("lumi", drives={"social": 0.9, "safety": 0.4})
            store.update_state("lumi", mind={"boredom": 0.77, "recent_goals": ["explore:new_area"]})
            store.update_state("lumi", world_model={
                "dimension": "minecraft:overworld",
                "last_position": {"x": 12, "y": 64, "z": -3},
                "recent_discoveries": ["发现村庄"],
            })
            store.append_episode(
                "lumi", "discovery", "我在河边发现了一个村庄",
                outcome="记住入口位置", salience=0.9,
                location={"x": 12, "y": 64, "z": -3}, participants=["Alex"],
            )

            reopened = MemoryStore(database)
            self.assertEqual("开心", reopened.get_state("lumi", {})["mood"])
            self.assertEqual(0.9, reopened.get_state("lumi", {})["drives"]["social"])
            self.assertEqual(0.4, reopened.get_state("lumi", {})["drives"]["safety"])
            self.assertEqual(0.77, reopened.get_state("lumi", {})["mind"]["boredom"])
            self.assertEqual(["explore:new_area"], reopened.get_state("lumi", {})["mind"]["recent_goals"])
            self.assertEqual("minecraft:overworld", reopened.get_state("lumi", {})["world_model"]["dimension"])
            episode = reopened.relevant_episodes("lumi", "河边村庄", 3)[0]
            self.assertIn("村庄", episode.summary)
            self.assertEqual("Alex", episode.participants[0])
            self.assertEqual(1, len(reopened.search("lumi", "樱花树下", 3)))

    def test_state_values_are_clamped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MemoryStore(Path(directory) / "memory.sqlite3")
            store.get_state("lumi", {})
            state = store.update_state("lumi", trust=99, affection=-2)
            self.assertEqual(1.0, state["trust"])
            self.assertEqual(0.0, state["affection"])
            state = store.update_state("lumi", drives={"social": 12, "energy": -1})
            self.assertEqual(1.0, state["drives"]["social"])
            self.assertEqual(0.0, state["drives"]["energy"])


if __name__ == "__main__":
    unittest.main()
