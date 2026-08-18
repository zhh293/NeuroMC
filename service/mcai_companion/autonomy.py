from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import Action, Decision, GameContext


@dataclass(frozen=True, slots=True)
class InitiativeOption:
    priority: int
    goal: str
    reason: str
    suggested_action: str


class InitiativePlanner:
    """Turns a world snapshot into safe, self-started goals.

    The language model still chooses what the companion wants to do.  This
    planner gives it concrete affordances and guarantees that an autonomous
    turn does not degrade into promises with no matching game action.
    """

    def __init__(
        self,
        level: float,
        allow_gathering: bool,
        allow_crafting: bool,
        allow_combat: bool,
        allow_building: bool,
    ) -> None:
        self.level = min(1.0, max(0.0, level))
        self.allow_gathering = allow_gathering
        self.allow_crafting = allow_crafting
        self.allow_combat = allow_combat
        self.allow_building = allow_building

    def describe(self, context: GameContext, state: dict[str, Any]) -> str:
        options = self.options(context, state)
        if not options:
            return "- 当前没有必须执行的事务；可以观察、休息、聊天，或延续已有目标。"
        return "\n".join(
            f"- {item.goal}：{item.reason}；建议动作 {item.suggested_action}"
            for item in options[:5]
        )

    def options(self, context: GameContext, state: dict[str, Any]) -> list[InitiativeOption]:
        world = context.world
        drives = state.get("drives") if isinstance(state.get("drives"), dict) else {}
        curiosity = float(drives.get("curiosity", 0.5))
        safety = float(drives.get("safety", 0.8))
        energy = float(drives.get("energy", 0.7))
        social = float(drives.get("social", 0.4))
        mind = state.get("mind") if isinstance(state.get("mind"), dict) else {}
        boredom = float(mind.get("boredom", 0.18))
        options: list[InitiativeOption] = []

        health = float(world.get("companion_health", 20) or 0)
        max_health = max(1.0, float(world.get("companion_max_health", 20) or 20))
        inventory = self._list(world, "inventory")
        if health / max_health < 0.65 and any(bool(item.get("food")) for item in inventory):
            options.append(InitiativeOption(95, "照顾自己的伤势", "生命较低且背包里有食物", "consume_item"))

        hostiles = self._list(world, "nearby_hostiles")
        if hostiles:
            if self.allow_combat and safety >= 0.3 and energy >= 0.25:
                options.append(InitiativeOption(100, "处理眼前威胁", "附近存在敌对生物", "attack_hostile"))
            else:
                options.append(InitiativeOption(100, "先保证安全", "附近有威胁且当前不适合战斗", "follow_player 或 stay"))

        dropped = self._list(world, "nearby_dropped_items")
        if dropped:
            options.append(InitiativeOption(85, "收好附近掉落物", "物品可能消失，也可能对之后有用", "pick_up_nearby"))

        mature_crops = [item for item in self._list(world, "nearby_farm_blocks") if bool(item.get("mature"))]
        if self.allow_gathering and mature_crops:
            options.append(InitiativeOption(72, "收割并补种成熟作物", "附近农田已经成熟", "farm"))

        furnaces = self._list(world, "nearby_furnaces")
        if self.allow_crafting and any(
            any(isinstance(slot, dict) and slot.get("slot") == 2 for slot in furnace.get("slots", []))
            for furnace in furnaces
        ):
            options.append(InitiativeOption(70, "收取熔炼产物", "附近炉子已有产物", "use_furnace"))

        if bool(world.get("night")) and self._list(world, "nearby_beds") and energy < 0.65:
            options.append(InitiativeOption(68, "找床休息", "已经入夜且精力需要恢复", "sleep_nearby"))

        mineable = self._autonomous_mineable(world)
        if self.allow_gathering and mineable and curiosity * self.level >= 0.35 and energy >= 0.3:
            block = str(mineable[0].get("block", "资源"))
            options.append(InitiativeOption(65, "主动收集有用资源", f"观察到可采集的 {block}", "collect_blocks"))

        recipe = self._useful_recipe(world)
        if self.allow_crafting and recipe and self.level >= 0.45:
            options.append(InitiativeOption(58, "整理材料并制作生存用品", f"背包材料足够制作 {recipe}", "craft"))

        equipment = world.get("equipment") if isinstance(world.get("equipment"), dict) else {}
        if any(bool(item.get("damageable")) for item in inventory) and not equipment.get("mainhand"):
            options.append(InitiativeOption(52, "检查并换上合适装备", "背包里有工具或装备但主手空着", "equip_best"))

        if len(inventory) >= 12:
            options.append(InitiativeOption(30, "整理背包", "背包物品种类较多", "sort_inventory"))

        positions = self._list(world, "nearby_place_positions")
        if self.allow_building and positions and self._safe_building_slot(world) is not None and self.level >= 0.75:
            options.append(InitiativeOption(35, "构思一个小型实用设施", "附近有安全空位且背包有建材", "build"))

        waypoints = world.get("waypoints") if isinstance(world.get("waypoints"), dict) else {}
        if waypoints and curiosity >= 0.55 and energy >= 0.4 and boredom >= 0.35:
            options.append(InitiativeOption(
                24 + int(boredom * 16), "回访一个记住的地点",
                "想确认过去记住的地点现在有什么变化", "visit_landmark",
            ))

        if curiosity >= 0.6 and energy >= 0.35:
            options.append(InitiativeOption(
                20 + int(boredom * 18), "探索附近环境",
                "好奇心较高，想亲自发现一些新东西", "explore"
            ))
        if social >= 0.72 and not hostiles:
            options.append(InitiativeOption(
                18 + int(social * 10), "主动和玩家分享观察或想法",
                "社交需求已经积累，但只在真有话想说时开口", "say"
            ))
        return self._rank_by_mind(options, mind)

    def ground_autonomous_action(
        self,
        context: GameContext,
        state: dict[str, Any],
        decision: Decision,
    ) -> str | None:
        if context.event_type == "chat" or self.level <= 0.0:
            return None
        task = state.get("task") if isinstance(state.get("task"), dict) else {}
        game_skill = context.world.get("active_skill") if isinstance(context.world.get("active_skill"), dict) else {}
        durable_task = bool(task.get("id")) and bool(task.get("kind"))
        if (durable_task and task.get("status") in {"active", "running", "waiting"}) \
            or game_skill.get("status") in {"running", "waiting"}:
            return None
        action_types = {action.type for action in decision.actions}
        operational = action_types - {"say", "look_at_player", "wander_nearby", "move_to"}
        options = self.options(context, state)
        if not options:
            return None

        top = options[0]
        # A model-selected concrete action takes precedence over the fallback.
        if operational:
            return None
        action = self._action_for(top.suggested_action, context.world)
        if action is None or action.type in action_types:
            return None
        # Replace aimless wandering when a concrete opportunity is visible.
        decision.actions = [
            item for item in decision.actions if item.type not in {"wander_nearby", "move_to", "look_at_player"}
        ]
        decision.actions.append(action)
        if not decision.goal or decision.goal in {"熟悉附近环境", "认识周围的世界"}:
            decision.goal = top.goal
        return f"自主意图兜底：{top.reason}，已补全 {action.type} 动作"

    def enforce_permissions(self, context: GameContext, decision: Decision) -> list[str]:
        if context.event_type == "chat":
            return []
        permissions = {
            "mine_block": self.allow_gathering,
            "farm_block": self.allow_gathering,
            "craft_basic": self.allow_crafting,
            "craft_item": self.allow_crafting,
            "use_furnace": self.allow_crafting,
            "attack_hostile": self.allow_combat,
            "place_block": self.allow_building,
            "build_blueprint": self.allow_building,
        }
        accepted: list[Action] = []
        warnings: list[str] = []
        for action in decision.actions:
            if action.type == "begin_skill":
                kind = str(action.args.get("kind", ""))
                allowed = {
                    "collect_blocks": self.allow_gathering,
                    "collect_drops": self.allow_gathering,
                    "farm": self.allow_gathering,
                    "guard": self.allow_combat,
                    "craft": self.allow_crafting,
                    "smelt": self.allow_crafting,
                    "store": self.allow_crafting,
                    "build": self.allow_building,
                }.get(kind, True)
                if not allowed:
                    warnings.append(f"自主权限未开放，已阻止持续技能 {kind}")
                    continue
            if action.type in permissions and not permissions[action.type]:
                warnings.append(f"自主权限未开放，已阻止 {action.type}")
            else:
                accepted.append(action)
        decision.actions = accepted
        return warnings

    def _action_for(self, suggestion: str, world: dict[str, Any]) -> Action | None:
        if suggestion == "attack_hostile":
            hostiles = self._list(world, "nearby_hostiles")
            distance = min((float(item.get("distance", 8)) for item in hostiles), default=8.0)
            return Action("attack_hostile", {"radius": min(12, max(2, distance + 1))})
        if suggestion == "pick_up_nearby":
            dropped = self._list(world, "nearby_dropped_items")
            target = str(dropped[0].get("item", "*")) if dropped else "*"
            return Action("begin_skill", {
                "kind": "collect_drops", "target": target,
                "count": max(1, sum(int(item.get("count", 1) or 1) for item in dropped)),
                "radius": 16, "return_to_player": False, "player_directed": False,
            })
        if suggestion == "collect_blocks":
            blocks = self._autonomous_mineable(world)
            if blocks:
                block = blocks[0]
                return Action("begin_skill", {
                    "kind": "collect_blocks", "target": str(block.get("block", "*")),
                    "count": 6, "radius": 16, "return_to_player": False, "player_directed": False,
                })
        if suggestion == "craft":
            recipe = self._useful_recipe(world)
            if recipe:
                item = {
                    "torches": "minecraft:torch", "crafting_table": "minecraft:crafting_table",
                    "sticks": "minecraft:stick", "planks": "minecraft:oak_planks",
                }.get(recipe, recipe)
                return Action("begin_skill", {
                    "kind": "craft", "target": item, "count": 1, "radius": 8,
                    "return_to_player": False, "player_directed": False,
                })
        if suggestion == "consume_item":
            food = next((item for item in self._list(world, "inventory") if bool(item.get("food"))), None)
            if food:
                return Action("consume_item", {"inventory_slot": food.get("slot")})
        if suggestion == "farm":
            crops = [item for item in self._list(world, "nearby_farm_blocks") if bool(item.get("mature"))]
            if crops:
                return Action("begin_skill", {
                    "kind": "farm", "target": "mature_crops", "count": min(32, len(crops)),
                    "radius": 16, "return_to_player": False, "player_directed": False,
                })
        if suggestion == "use_furnace":
            for furnace in self._list(world, "nearby_furnaces"):
                if any(isinstance(slot, dict) and slot.get("slot") == 2 for slot in furnace.get("slots", [])):
                    return Action("use_furnace", {
                        **{key: furnace.get(key) for key in ("x", "y", "z")},
                        "mode": "collect_output",
                        "inventory_slot": 0,
                    })
        if suggestion == "sleep_nearby":
            beds = self._list(world, "nearby_beds")
            if beds:
                return Action("sleep_nearby", {key: beds[0].get(key) for key in ("x", "y", "z")})
        if suggestion == "equip_best":
            return Action("equip_best", {})
        if suggestion == "sort_inventory":
            return Action("sort_inventory", {})
        if suggestion == "build":
            if self._safe_building_slot(world) is not None:
                return Action("begin_skill", {
                    "kind": "build", "target": "marker", "count": 2, "radius": 8,
                    "return_to_player": False, "player_directed": False,
                })
        if suggestion == "explore":
            return Action("begin_skill", {
                "kind": "explore", "target": "new_area", "count": 24, "radius": 24,
                "return_to_player": False, "player_directed": False,
            })
        if suggestion == "visit_landmark":
            waypoints = world.get("waypoints") if isinstance(world.get("waypoints"), dict) else {}
            selected = next(
                ((str(name), position) for name, position in waypoints.items() if isinstance(position, dict)),
                None,
            )
            if selected is not None:
                name, position = selected
                if all(isinstance(position.get(axis), (int, float)) for axis in ("x", "y", "z")):
                    return Action("begin_skill", {
                        "kind": "travel", "target": name, "count": 1, "radius": 4,
                        "x": position["x"], "y": position["y"], "z": position["z"],
                        "return_to_player": False, "player_directed": False,
                    })
        return None

    @staticmethod
    def _rank_by_mind(options: list[InitiativeOption], mind: dict[str, Any]) -> list[InitiativeOption]:
        preferences = mind.get("preferences") if isinstance(mind.get("preferences"), dict) else {}
        recent = [str(item) for item in mind.get("recent_goals", [])] \
            if isinstance(mind.get("recent_goals"), list) else []
        preference_key = {
            "collect_blocks": "gather", "pick_up_nearby": "gather", "farm": "gather",
            "explore": "explore", "visit_landmark": "explore", "build": "build", "craft": "craft", "smelt": "craft",
            "say": "social", "attack_hostile": "combat", "sort_inventory": "organize",
        }
        signature_key = {
            "collect_blocks": "collect_blocks:", "pick_up_nearby": "collect_drops:",
            "farm": "farm:", "explore": "explore:", "visit_landmark": "travel:",
            "build": "build:", "craft": "craft:",
        }
        ranked: list[InitiativeOption] = []
        for option in options:
            key = preference_key.get(option.suggested_action, "")
            preference = float(preferences.get(key, 0.5)) if key else 0.5
            repeat_prefix = signature_key.get(option.suggested_action, "")
            repeats = sum(1 for item in recent[-5:] if repeat_prefix and item.startswith(repeat_prefix))
            # Emergencies remain dominant. Leisure goals adapt to experience and
            # are strongly discouraged from repeating on consecutive cycles.
            adjustment = 0 if option.priority >= 85 else int((preference - 0.5) * 28) - repeats * 13
            ranked.append(InitiativeOption(
                max(0, option.priority + adjustment), option.goal, option.reason, option.suggested_action
            ))
        return sorted(ranked, key=lambda item: item.priority, reverse=True)

    @staticmethod
    def _list(world: dict[str, Any], key: str) -> list[dict[str, Any]]:
        value = world.get(key)
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    def _autonomous_mineable(self, world: dict[str, Any]) -> list[dict[str, Any]]:
        blocks = self._list(world, "nearby_mineable_blocks")
        return blocks

    def _useful_recipe(self, world: dict[str, Any]) -> str | None:
        counts: dict[str, int] = {}
        for item in self._list(world, "inventory"):
            item_id = str(item.get("item", ""))
            counts[item_id] = counts.get(item_id, 0) + int(item.get("count", 0) or 0)
        total = lambda fragment: sum(count for name, count in counts.items() if fragment in name)
        if total("coal") >= 1 and total("stick") >= 1 and total("torch") < 8:
            return "torches"
        if total("planks") >= 4 and total("crafting_table") == 0:
            return "crafting_table"
        if total("planks") >= 2 and total("stick") < 4:
            return "sticks"
        if total("_log") >= 1 and total("planks") < 4:
            return "planks"
        return None

    def _safe_building_slot(self, world: dict[str, Any]) -> int | None:
        fragments = ("planks", "wool", "cobblestone", "stone", "dirt", "glass", "torch", "crafting_table")
        for item in self._list(world, "inventory"):
            if any(fragment in str(item.get("item", "")) for fragment in fragments):
                slot = item.get("slot")
                return slot if isinstance(slot, int) else None
        return None
