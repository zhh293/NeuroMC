from __future__ import annotations

import unittest

from mcai_companion.models import Action, Decision
from mcai_companion.policy import ActionPolicy
from mcai_companion.tools import default_registry


class PolicyTests(unittest.TestCase):
    def test_unknown_and_invalid_actions_are_rejected(self) -> None:
        policy = ActionPolicy(default_registry(), frozenset({"move_to", "stay"}), 4)
        decision, warnings = policy.sanitize(
            Decision(
                reply="走吧",
                actions=[
                    Action("shell", {"command": "format c:"}),
                    Action("move_to", {"x": "far", "y": 64, "z": 1}),
                    Action("stay", {}),
                ],
            )
        )
        self.assertEqual(["stay"], [action.type for action in decision.actions])
        self.assertEqual(2, len(warnings))

    def test_action_count_is_bounded(self) -> None:
        policy = ActionPolicy(default_registry(), frozenset({"stay"}), 1)
        decision, warnings = policy.sanitize(Decision("嗯", [Action("stay"), Action("stay")]))
        self.assertEqual(1, len(decision.actions))
        self.assertTrue(any("截断" in warning for warning in warnings))

    def test_relationship_delta_is_clamped_and_filtered(self) -> None:
        policy = ActionPolicy(default_registry(), frozenset(), 0)
        decision, _ = policy.sanitize(
            Decision("嗯", relationship_delta={"trust": 9.0, "respect": -9.0, "admin": 1.0})
        )
        self.assertEqual({"trust": 0.05, "respect": -0.05}, decision.relationship_delta)

    def test_inventory_action_bounds_are_enforced(self) -> None:
        policy = ActionPolicy(default_registry(), frozenset({"equip", "drop_item"}), 4)
        decision, warnings = policy.sanitize(
            Decision(
                "",
                [
                    Action("equip", {"inventory_slot": 99, "slot": "head"}),
                    Action("drop_item", {"slot": 0, "count": 999}),
                ],
            )
        )
        self.assertEqual([], decision.actions)
        self.assertEqual(2, len(warnings))

    def test_high_impact_actions_require_bounded_arguments(self) -> None:
        allowed = frozenset({"attack_hostile", "mine_block", "place_block", "craft_basic"})
        policy = ActionPolicy(default_registry(), allowed, 8)
        decision, warnings = policy.sanitize(
            Decision(
                "",
                [
                    Action("attack_hostile", {"radius": 99}),
                    Action("mine_block", {"x": 1, "y": 64, "z": 2}),
                    Action("place_block", {"x": 1, "y": 64, "z": 2, "inventory_slot": 18}),
                    Action("craft_basic", {"recipe": "diamonds", "batches": 1}),
                    Action("craft_basic", {"recipe": "sticks", "batches": 2}),
                ],
            )
        )
        self.assertEqual(["mine_block", "craft_basic"], [action.type for action in decision.actions])
        self.assertEqual(3, len(warnings))

    def test_exact_duplicate_actions_are_removed(self) -> None:
        policy = ActionPolicy(default_registry(), frozenset({"craft_basic"}), 4)
        action = Action("craft_basic", {"recipe": "sticks", "batches": 2})
        decision, warnings = policy.sanitize(Decision("", [action, action]))
        self.assertEqual(1, len(decision.actions))
        self.assertTrue(any("重复" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()
