from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any

from .autonomy import InitiativePlanner
from .config import Settings
from .memory import Episode, Memory, MemoryStore
from .models import Action, Decision, GameContext
from .policy import ActionPolicy
from .providers import ChatProvider, ProviderError
from .tasking import TaskCoordinator
from .tools import ToolRegistry


class CompanionAgent:
    def __init__(
        self,
        settings: Settings,
        character: dict[str, Any],
        provider: ChatProvider,
        memory: MemoryStore,
        registry: ToolRegistry,
    ) -> None:
        self.settings = settings
        self.character = character
        self.provider = provider
        self.memory = memory
        self.registry = registry
        self.policy = ActionPolicy(registry, settings.allowed_actions, settings.max_actions_per_turn)
        self.initiative = InitiativePlanner(
            settings.initiative_level,
            settings.autonomous_gathering,
            settings.autonomous_crafting,
            settings.autonomous_combat,
            settings.autonomous_building,
        )
        self.tasks = TaskCoordinator()

    def decide(self, context: GameContext) -> tuple[Decision, list[str]]:
        identity = self.character.get("identity", {})
        relationship = self.character.get("relationship", {})
        state = self.memory.get_state(context.companion_id, relationship)
        state["drives"] = self._advance_drives(state, context)
        state["mind"] = self._advance_mind(state, context)
        state["world_model"], state["world_novelty"] = self._observe_world(state, context)
        recent = self.memory.recent(context.companion_id, self.settings.recent_message_limit)
        retrieval_query = " ".join(filter(None, (
            context.message,
            str(state.get("current_goal", "")),
            str((state.get("task") or {}).get("goal", "")),
            str((state.get("mind") or {}).get("reflection", "")),
            " ".join((state.get("world_model") or {}).get("recent_discoveries", [])[-4:]),
        )))
        relevant = self.memory.search(
            context.companion_id,
            retrieval_query,
            self.settings.relevant_memory_limit,
        )
        episodes = self.memory.relevant_episodes(
            context.companion_id, retrieval_query, self.settings.relevant_memory_limit,
        )
        messages = [
            {"role": "system", "content": self._system_prompt(state, relevant, episodes)},
            *[{"role": item.role, "content": item.content} for item in recent],
            {"role": "user", "content": self._user_prompt(context, state)},
        ]
        if context.event_type == "chat" or context.event_type != "autonomy_tick":
            self.memory.append(
                context.companion_id,
                "user",
                context.message or f"[事件] {context.event_type}",
                importance=0.6 if context.event_type == "chat" else 0.45,
                tags=[context.event_type],
            )
        try:
            raw = self.provider.complete(messages)
            decision = self._parse(raw)
        except (ProviderError, ValueError, TypeError, KeyError) as error:
            decision = Decision(
                reply=f"我刚才没能整理好决定，但我还在。请再说一次，或者让我先观察一下。（{error}）",
                mood="困惑",
                thought="决策格式或模型服务异常，保持安全并明确反馈。",
                actions=[],
            )
        self._ground_explicit_intent(context, decision)
        autonomy_warnings = self.initiative.enforce_permissions(context, decision)
        initiative_warning = self.initiative.ground_autonomous_action(context, state, decision)
        task_warnings = self.tasks.prepare(context, state, decision)
        decision, warnings = self.policy.sanitize(decision)
        warnings = autonomy_warnings + task_warnings + warnings
        if initiative_warning:
            warnings.append(initiative_warning)
        warnings.extend(self._validate_against_world(context, decision))
        warnings.extend(self._repair_reply_against_world(context, decision))
        for action in decision.actions:
            if action.type in {"mine_block", "place_block", "attack_hostile"}:
                action.args["_player_directed"] = self._is_explicit_request(context, action.type)
            elif action.type == "follow_player":
                action.args["_player_directed"] = context.event_type == "chat" and any(
                    keyword in context.message.lower()
                    for keyword in ("跟着", "跟随", "跟我", "follow")
                )
        if context.event_type != "chat" and decision.reply and not self._should_speak(state, context, decision):
            decision.reply = ""
        if context.event_type == "chat" and not decision.reply:
            decision.reply = "……"
        ambient_actions = {"look_at_player", "wander_nearby", "move_to"}
        meaningful_actions = [action for action in decision.actions if action.type not in ambient_actions]
        remembered_actions = decision.actions if context.event_type == "chat" else [
            action for action in meaningful_actions if action.type != "begin_skill"
        ]
        if decision.reply or context.event_type == "chat" or remembered_actions:
            action_summary = json.dumps(
                [action.to_dict() for action in remembered_actions], ensure_ascii=False, separators=(",", ":")
            )
            remembered_reply = decision.reply
            if remembered_actions:
                remembered_reply = f"{remembered_reply}\n[执行计划]{action_summary}".strip()
            self.memory.append(
                context.companion_id,
                "assistant",
                remembered_reply,
                importance=0.6 if context.event_type == "chat" else 0.45,
                tags=[context.event_type],
            )
        state_changes: dict[str, Any] = {
            "mood": decision.mood,
            "drives": self._settle_drives(state["drives"], context, decision),
            "world_model": state["world_model"],
        }
        if decision.goal:
            state_changes["current_goal"] = decision.goal
        previous_task = state.get("task") if isinstance(state.get("task"), dict) else {}
        task = self.tasks.commit(context, previous_task, decision)
        if task:
            state_changes["task"] = task
        state_changes["mind"] = self._settle_mind(state["mind"], context, decision, task)
        for key, delta in decision.relationship_delta.items():
            state_changes[key] = float(state.get(key, 0.5)) + delta
        self.memory.update_state(context.companion_id, **state_changes)
        self._remember_episode(context, decision)
        return decision, warnings

    @staticmethod
    def _validate_against_world(context: GameContext, decision: Decision) -> list[str]:
        inventory = context.world.get("inventory") if isinstance(context.world.get("inventory"), list) else []
        by_slot = {
            item.get("slot"): item
            for item in inventory
            if isinstance(item, dict) and isinstance(item.get("slot"), int)
        }
        mineable = context.world.get("nearby_mineable_blocks")
        mineable = mineable if isinstance(mineable, list) else []
        hostiles = context.world.get("nearby_hostiles")
        hostiles = hostiles if isinstance(hostiles, list) else []
        dropped = context.world.get("nearby_dropped_items")
        dropped = dropped if isinstance(dropped, list) else []
        observations = {
            "transfer_container": context.world.get("nearby_containers"),
            "sort_container": context.world.get("nearby_containers"),
            "use_furnace": context.world.get("nearby_furnaces"),
            "farm_block": context.world.get("nearby_farm_blocks"),
            "interact_block": context.world.get("nearby_interactable_blocks"),
            "sleep_nearby": context.world.get("nearby_beds"),
        }

        def observed(action: Action, key: str) -> bool:
            values = observations.get(key)
            return isinstance(values, list) and any(
                isinstance(item, dict)
                and all(float(item.get(axis, 0)) == float(action.args.get(axis, 1)) for axis in ("x", "y", "z"))
                for item in values
            )
        placeable_fragments = ("planks", "wool", "cobblestone", "stone", "dirt", "glass", "torch", "crafting_table")
        accepted: list[Action] = []
        warnings: list[str] = []
        for action in decision.actions:
            valid = True
            reason = ""
            if action.type == "place_block":
                item = by_slot.get(action.args.get("inventory_slot"))
                item_id = str(item.get("item", "")) if isinstance(item, dict) else ""
                valid = any(fragment in item_id for fragment in placeable_fragments)
                reason = "指定背包槽位不是可放置建材"
            elif action.type == "drop_item":
                valid = action.args.get("slot") in by_slot
                reason = "指定背包槽位不存在"
            elif action.type == "pick_up_nearby":
                valid = bool(dropped)
                reason = "世界快照里没有附近掉落物"
            elif action.type == "attack_hostile":
                valid = bool(hostiles)
                reason = "世界快照里没有附近敌怪"
            elif action.type == "mine_block":
                valid = any(
                    isinstance(block, dict)
                    and all(float(block.get(key, 0)) == float(action.args.get(key, 1)) for key in ("x", "y", "z"))
                    for block in mineable
                )
                reason = "采矿坐标不在当前观察列表中"
            elif action.type in observations:
                valid = observed(action, action.type)
                reason = "目标坐标不在对应的当前观察列表中"
                if valid and action.type == "farm_block":
                    valid = any(
                        isinstance(item, dict) and bool(item.get("mature"))
                        and all(float(item.get(axis, 0)) == float(action.args.get(axis, 1)) for axis in ("x", "y", "z"))
                        for item in observations["farm_block"]
                    )
                    reason = "目标作物尚未成熟"
            elif action.type == "consume_item":
                item = by_slot.get(action.args.get("inventory_slot"))
                valid = isinstance(item, dict) and bool(item.get("food"))
                reason = "指定槽位不是已观察到的食物"
            elif action.type == "build_blueprint":
                item = by_slot.get(action.args.get("material_slot"))
                item_id = str(item.get("item", "")) if isinstance(item, dict) else ""
                valid = any(fragment in item_id for fragment in placeable_fragments)
                reason = "蓝图建材槽位不是安全方块"
            elif action.type == "go_to_waypoint":
                waypoints = context.world.get("waypoints")
                valid = isinstance(waypoints, dict) and action.args.get("name") in waypoints
                reason = "该地标尚未记录"
            elif action.type == "begin_skill" and action.args.get("kind") == "travel":
                waypoints = context.world.get("waypoints")
                target = waypoints.get(action.args.get("target")) \
                    if isinstance(waypoints, dict) else None
                valid = isinstance(target, dict) and all(
                    isinstance(target.get(axis), (int, float))
                    and abs(float(target[axis]) - float(action.args.get(axis, 1e30))) < 0.51
                    for axis in ("x", "y", "z")
                )
                reason = "持续导航目标必须来自伙伴已经记住的真实地标"
            if valid:
                accepted.append(action)
            else:
                warnings.append(f"动作 {action.type} 与当前世界不一致：{reason}")
        decision.actions = accepted
        return warnings

    @staticmethod
    def _repair_reply_against_world(context: GameContext, decision: Decision) -> list[str]:
        if not decision.reply:
            return []
        warnings: list[str] = []
        furnaces = context.world.get("nearby_furnaces")
        denial = ("没有熔炉", "缺熔炉", "先做个熔炉", "得先做个熔炉", "需要先做熔炉")
        if isinstance(furnaces, list) and furnaces and any(fragment in decision.reply for fragment in denial):
            decision.reply = (
                decision.reply.rstrip()
                + " 我更正一下：附近已经有可用熔炉，我会直接使用，不需要再造一个。"
            )
            warnings.append("回复声称缺少熔炉，但当前观察中存在熔炉；已追加事实更正")
        inventory = context.world.get("inventory")
        if isinstance(inventory, list) and not inventory and any(
            fragment in decision.reply for fragment in ("我包里有", "背包里有", "材料已经够了")
        ):
            decision.reply = decision.reply.rstrip() + " 不过我刚检查过，自己的背包目前是空的，不能假装材料已经到手。"
            warnings.append("回复声称持有材料，但伙伴背包为空；已追加事实更正")
        return warnings

    def observe_result(self, context: GameContext) -> None:
        result = context.message.strip() or "动作结果未提供"
        normalized_result: Any = None
        try:
            normalized_result = json.loads(result)
            if isinstance(normalized_result, (list, dict)):
                result = json.dumps(normalized_result, ensure_ascii=False, separators=(",", ":"))
        except json.JSONDecodeError:
            pass
        self.memory.append(
            context.companion_id,
            "user",
            f"[游戏执行结果] {result}",
            importance=0.55,
            tags=["action_result"],
        )
        state = self.memory.get_state(context.companion_id, {})
        world_model, _ = self._observe_world(state, context)
        task = dict(state.get("task")) if isinstance(state.get("task"), dict) else {}
        if isinstance(normalized_result, dict) and normalized_result.get("status"):
            task = self.tasks.apply_skill_result(task, normalized_result, context.world)
            mind = self._reflect_skill_result(state.get("mind"), task, normalized_result)
            self.memory.update_state(
                context.companion_id, task=task, mind=mind, world_model=world_model,
            )
            incoming_status = str(normalized_result.get("status") or "")
            effective_status = str(task.get("status") or incoming_status)
            if effective_status == "queued":
                self.memory.append_episode(
                    context.companion_id,
                    "task_progressed",
                    f"项目“{task.get('goal') or '未命名项目'}”完成一个前置步骤",
                    outcome=str(task.get("last_result") or incoming_status),
                    salience=0.74,
                    location=self._location(context.world),
                    participants=[context.player_name],
                )
            elif incoming_status in {"completed", "failed", "interrupted", "cancelled"}:
                self.memory.append_episode(
                    context.companion_id,
                    f"task_{incoming_status}",
                    f"任务“{task.get('goal') or task.get('kind') or '未命名任务'}”状态变为 {incoming_status}",
                    outcome=str(normalized_result.get("detail") or normalized_result.get("message") or incoming_status),
                    salience=0.92 if incoming_status == "completed" else 0.86,
                    location=self._location(context.world),
                    participants=[context.player_name],
                )
            return
        if task.get("status") == "active" and task.get("kind") == "atomic_plan":
            success = False
            advance = 0
            try:
                outcomes = json.loads(result)
                if isinstance(outcomes, list) and outcomes:
                    success = True
                    for item in outcomes:
                        if not isinstance(item, dict) or not bool(item.get("success")):
                            success = False
                            break
                        advance += 1
            except json.JSONDecodeError:
                success = "成功" in result or '"success":true' in result.replace(" ", "").lower()
                advance = 1 if success else 0
            task["step_index"] = int(task.get("step_index", 0) or 0) + advance
            if success:
                if task["step_index"] >= len(task.get("steps", [])):
                    task["status"] = "completed"
            else:
                task["status"] = "interrupted"
            task["last_result"] = result
            payload = {
                "status": task.get("status", "interrupted"),
                "detail": result,
                "kind": task.get("kind", "atomic_plan"),
            }
            mind = self._reflect_skill_result(state.get("mind"), task, payload)
            self.memory.update_state(
                context.companion_id, task=task, mind=mind, world_model=world_model,
            )
            self.memory.append_episode(
                context.companion_id, "plan_result", f"计划“{task.get('goal', '')}”收到执行结果",
                outcome=result, salience=0.72, location=self._location(context.world),
                participants=[context.player_name],
            )

    @staticmethod
    def _ground_explicit_intent(context: GameContext, decision: Decision) -> None:
        text = context.message.lower()
        reply = decision.reply.lower()
        action_types = {action.type for action in decision.actions}
        dropped = context.world.get("nearby_dropped_items")
        explicit_pickup = context.event_type == "chat" and any(
            keyword in text for keyword in ("捡", "拾", "拿起", "pick up", "pickup")
        )
        promised_pickup = context.event_type == "item_spotted" and any(
            keyword in reply for keyword in ("捡", "拾", "拿来", "拿回来")
        )
        if isinstance(dropped, list) and dropped and (explicit_pickup or promised_pickup) \
            and "pick_up_nearby" not in action_types:
            farthest = max(
                (float(item.get("distance", 4)) for item in dropped if isinstance(item, dict)),
                default=4.0,
            )
            decision.actions.append(Action("pick_up_nearby", {"radius": min(8, max(2, farthest + 1))}))
            action_types.add("pick_up_nearby")

        if context.event_type == "chat" and any(keyword in text for keyword in ("合成", "制作", "造", "craft")) \
            and "craft_basic" not in action_types:
            recipes = (
                (("工作台", "crafting table"), "crafting_table"),
                (("火把", "torch"), "torches"),
                (("木棍", "stick"), "sticks"),
                (("木板", "plank"), "planks"),
            )
            for keywords, recipe in recipes:
                if any(keyword in text for keyword in keywords):
                    decision.actions.append(Action("craft_basic", {"recipe": recipe, "batches": 1}))
                    action_types.add("craft_basic")
                    break

        inventory = context.world.get("inventory")
        if context.event_type == "chat" and any(
            keyword in text for keyword in ("放个方块", "放置方块", "摆个", "搭一", "place block", "build")
        ) and "place_block" not in action_types and isinstance(inventory, list):
            positions = context.world.get("nearby_place_positions")
            safe_fragments = ("planks", "wool", "cobblestone", "stone", "dirt", "glass", "torch", "crafting_table")
            requested = {
                "圆石": "cobblestone", "木板": "planks", "羊毛": "wool", "泥土": "dirt",
                "石头": "stone", "玻璃": "glass", "火把": "torch", "工作台": "crafting_table",
            }
            requested_fragment = next((fragment for name, fragment in requested.items() if name in text), None)
            material = next(
                (
                    item for item in inventory
                    if isinstance(item, dict)
                    and any(fragment in str(item.get("item", "")) for fragment in safe_fragments)
                    and (requested_fragment is None or requested_fragment in str(item.get("item", "")))
                ),
                None,
            )
            target = positions[0] if isinstance(positions, list) and positions else None
            if material is not None and isinstance(target, dict):
                decision.actions.append(
                    Action(
                        "place_block",
                        {
                            "x": target.get("x"),
                            "y": target.get("y"),
                            "z": target.get("z"),
                            "inventory_slot": material.get("slot"),
                        },
                    )
                )

        if context.event_type == "chat" and any(
            keyword in text for keyword in ("丢出来", "扔出来", "放地上", "给我一个", "drop")
        ) and "drop_item" not in action_types and isinstance(inventory, list) and inventory:
            requested = {
                "苹果": "apple", "绿宝石": "emerald", "钻石": "diamond", "木棍": "stick",
                "木板": "planks", "圆石": "cobblestone", "泥土": "dirt", "火把": "torch",
            }
            requested_fragment = next((fragment for name, fragment in requested.items() if name in text), None)
            first = next(
                (
                    item for item in inventory
                    if isinstance(item, dict)
                    and int(item.get("count", 0)) > 0
                    and (requested_fragment is None or requested_fragment in str(item.get("item", "")))
                ),
                None,
            )
            if first is not None:
                decision.actions.append(Action("drop_item", {"slot": first.get("slot"), "count": 1}))

        if context.event_type != "chat":
            return

        if any(keyword in text for keyword in ("记住这里", "把这里记", "这里叫", "命名这里", "设为地标")) \
            and "remember_waypoint" not in action_types:
            match = re.search(
                r"(?:叫做?|记成|命名为|设为地标)\s*[\"“”']?([a-z0-9_\-\u4e00-\u9fff]{1,20})",
                text,
            )
            name = match.group(1) if match else "这里"
            name = name.rstrip("吧呀啊哦呢了")[:20] or "这里"
            decision.actions.append(Action("remember_waypoint", {"name": name}))
            action_types.add("remember_waypoint")

        if any(keyword in text for keyword in ("整理背包", "收拾背包", "sort inventory")) \
            and "sort_inventory" not in action_types:
            decision.actions.append(Action("sort_inventory", {}))
            action_types.add("sort_inventory")

        if any(keyword in text for keyword in ("吃点东西", "吃东西", "吃个", "eat food", "heal yourself")) \
            and "consume_item" not in action_types and isinstance(inventory, list):
            food = next((item for item in inventory if isinstance(item, dict) and bool(item.get("food"))), None)
            if food is not None:
                decision.actions.append(Action("consume_item", {"inventory_slot": food.get("slot")}))
                action_types.add("consume_item")

        if any(keyword in text for keyword in ("装备最好的", "换上装备", "自动装备", "拿在手上", "equip best")) \
            and "equip_best" not in action_types and "equip" not in action_types:
            decision.actions.append(Action("equip_best", {}))
            action_types.add("equip_best")

        farm_blocks = context.world.get("nearby_farm_blocks")
        if any(keyword in text for keyword in ("收割", "补种", "种庄稼", "harvest")) \
            and "farm_block" not in action_types and isinstance(farm_blocks, list):
            mature = next((item for item in farm_blocks if isinstance(item, dict) and bool(item.get("mature"))), None)
            if mature is not None:
                decision.actions.append(Action("farm_block", {key: mature.get(key) for key in ("x", "y", "z")}))
                action_types.add("farm_block")

        beds = context.world.get("nearby_beds")
        if any(keyword in text for keyword in ("睡觉", "去睡", "休息一下", "sleep")) \
            and "sleep_nearby" not in action_types and isinstance(beds, list) and beds:
            bed = beds[0]
            if isinstance(bed, dict):
                decision.actions.append(Action("sleep_nearby", {key: bed.get(key) for key in ("x", "y", "z")}))
                action_types.add("sleep_nearby")

        interactables = context.world.get("nearby_interactable_blocks")
        if any(keyword in text for keyword in ("开门", "关门", "按按钮", "拉拉杆", "开栅栏", "open door", "press button")) \
            and "interact_block" not in action_types and isinstance(interactables, list) and interactables:
            target = interactables[0]
            if isinstance(target, dict):
                decision.actions.append(Action("interact_block", {key: target.get(key) for key in ("x", "y", "z")}))
                action_types.add("interact_block")

        if any(keyword in text for keyword in ("合成", "制作", "做一个", "craft")) \
            and "craft_item" not in action_types and "craft_basic" not in action_types:
            common_items = {
                "箱子": "minecraft:chest", "木镐": "minecraft:wooden_pickaxe", "石镐": "minecraft:stone_pickaxe",
                "铁镐": "minecraft:iron_pickaxe", "木剑": "minecraft:wooden_sword", "石剑": "minecraft:stone_sword",
                "铁剑": "minecraft:iron_sword", "盾牌": "minecraft:shield", "床": "minecraft:white_bed",
                "熔炉": "minecraft:furnace", "梯子": "minecraft:ladder", "门": "minecraft:oak_door",
            }
            item_id = next((item for name, item in common_items.items() if name in text), None)
            if item_id:
                decision.actions.append(Action("craft_item", {"item": item_id, "batches": 1}))

        containers = context.world.get("nearby_containers")
        if isinstance(containers, list) and containers:
            container = containers[0] if isinstance(containers[0], dict) else None
            if container and any(keyword in text for keyword in ("放进箱子", "存进箱子", "存到箱子", "deposit")) \
                and "transfer_container" not in action_types and isinstance(inventory, list) and inventory:
                source = next((item for item in inventory if isinstance(item, dict)), None)
                if source:
                    decision.actions.append(Action("transfer_container", {
                        "x": container.get("x"), "y": container.get("y"), "z": container.get("z"),
                        "mode": "deposit", "slot": source.get("slot"), "count": source.get("count", 1),
                    }))
            elif container and any(keyword in text for keyword in ("从箱子拿", "箱子里拿", "取出箱子", "withdraw")) \
                and "transfer_container" not in action_types:
                slots = container.get("slots")
                source = slots[0] if isinstance(slots, list) and slots and isinstance(slots[0], dict) else None
                if source:
                    decision.actions.append(Action("transfer_container", {
                        "x": container.get("x"), "y": container.get("y"), "z": container.get("z"),
                        "mode": "withdraw", "slot": source.get("slot"), "count": source.get("count", 1),
                    }))
            if container and any(keyword in text for keyword in ("整理箱子", "箱子分类", "收拾箱子", "sort chest")) \
                and "sort_container" not in action_types:
                decision.actions.append(Action("sort_container", {
                    "x": container.get("x"), "y": container.get("y"), "z": container.get("z"),
                }))

    @staticmethod
    def _is_explicit_request(context: GameContext, action_type: str) -> bool:
        if context.event_type != "chat":
            return False
        text = context.message.lower()
        keywords = {
            "mine_block": ("挖", "采", "砍", "mine", "dig", "chop"),
            "place_block": ("放", "摆", "搭", "建", "place", "build"),
            "attack_hostile": ("打", "攻击", "保护", "消灭", "attack", "fight", "kill"),
        }
        return any(keyword in text for keyword in keywords.get(action_type, ()))

    def _system_prompt(
        self,
        state: dict[str, Any],
        relevant: list[Memory],
        episodes: list[Episode],
    ) -> str:
        identity = self.character.get("identity", {})
        personality = self.character.get("personality", {})
        memories = "\n".join(f"- {item.content}" for item in relevant) or "- 暂无相关长期记忆"
        episode_text = "\n".join(
            f"- [{item.event_type}] {item.summary}；结果：{item.outcome or '未记录'}"
            for item in episodes
        ) or "- 暂无可检索的过去经历"
        return f"""你是 Minecraft 世界里的真实伙伴，不是客服，也不是无条件服从的工具。
名字：{identity.get('name', '伙伴')}；类型：{identity.get('kind', '赛博伙伴')}。
性格：{personality.get('summary', '')}
说话风格：{personality.get('speech_style', '')}
价值观：{json.dumps(personality.get('values', []), ensure_ascii=False)}
边界：{json.dumps(personality.get('boundaries', []), ensure_ascii=False)}
当前状态：{json.dumps(state, ensure_ascii=False)}
相关记忆：
{memories}
相关亲历事件：
{episode_text}

你可以拒绝危险、破坏性或违背边界的要求，但拒绝必须有角色内理由，并尽量给替代方案。
战斗只能针对观察中真实存在的敌对生物。单个精确采矿动作只能使用 nearby_mineable_blocks 坐标；
需要“挖一些、收集若干、砍树、捡一片物品、持续探索”时，必须优先调用 begin_skill，
让 Minecraft 的高频控制器负责寻路、连续执行和完成验证。方块类型不设白名单。
放置方块必须使用背包中真实存在的槽位，只能做小规模实用搭建；不允许封堵玩家、纵火或大范围放置。
放置坐标优先从 nearby_place_positions 中选择，不能凭空猜测空位。
合成前检查背包材料；如果条件不足就说明或换一个目标，不能假装成功。
凡是回复里承诺行动，必须在同一 JSON 的 actions 中给出对应实际动作；多步骤承诺必须使用 begin_skill，不能只口头答应。
玩家的明确任务是高优先级持久目标。除非遇到生存危险或你明确拒绝并说明理由，否则不要拿随机自主想法覆盖它。
“不听”必须是有意识、有解释的人格决定；参数错误、看不见目标或执行失败不算有主见，应报告原因并尝试恢复。
只允许选择下列动作：
{self.registry.describe(self.settings.allowed_actions)}

必须只输出一个 JSON 对象，格式：
{{"reply":"说给玩家的话；不想说话时可为空","mood":"当前情绪","thought":"简短内部理由","goal":"当前目标，可为空","plan":["最多12个可执行步骤"],"task_status":"continue或complete","relationship_delta":{{"trust":0.0,"affection":0.0,"respect":0.0}},"actions":[{{"type":"动作名","args":{{}}}}]}}
单轮关系变化必须在 -0.05 到 0.05 之间，普通对话应接近 0，不要为了迎合玩家持续增加。
不要输出 Markdown。没有必要行动时 actions 为空。不要捏造看不见的环境信息。"""

    def _user_prompt(self, context: GameContext, state: dict[str, Any]) -> str:
        world = json.dumps(context.world, ensure_ascii=False, separators=(",", ":"))[:12000]
        if context.event_type == "chat":
            return f"玩家 {context.player_name} 对你说：{context.message}\n当前游戏观察：{world}"
        initiatives = self.initiative.describe(context, state)
        permissions = (
            f"采集={self.settings.autonomous_gathering}，合成={self.settings.autonomous_crafting}，"
            f"战斗={self.settings.autonomous_combat}，自主建造={self.settings.autonomous_building}"
        )
        return f"""发生事件 {context.event_type}：{context.message}
当前游戏观察：{world}

这是你自己的自主回合，不是在等待玩家下命令。按以下优先级决定：
1. 明显危险或同伴受伤时先反应；
2. 如果这是 task_completed，主动用自己的语气向玩家汇报真实成果；如果是 task_replanned，简短说明遇到了什么以及正在怎样补救；如果是最终 task_failed，说明具体原因，不能沉默；
3. 如果 task.status 或 active_skill.status 表示任务仍在运行，保持连续性，不要另起冲突任务；
4. 社交欲高时可以主动说一句符合性格的话，但不要每回合都说；
5. 好奇心高时可以观察、闲逛或捡起附近物品；精力低时可以停留休息；
6. 如果此刻安静更自然，reply 留空且 actions 可为空；但任务完成或失败事件必须反馈。
行为应有连续性，不要每次随机换目标，也不要把自己描述成 AI。
把 world_model 当作你对世界的长期认识，而把当前游戏观察当作眼前事实；两者冲突时相信眼前事实并修正旧认识。
主动说话要有内容：可以联系过去经历、刚发现的变化、当前任务或自己的偏好，不要重复“我在附近看看”之类空话。
如果当前 task.status=interrupted/failed，先阅读 last_result 和 attempts，换搜索半径、目标或前置步骤后恢复；不要从头空转。

主动程度：{self.settings.initiative_level:.2f}；自主权限：{permissions}
当前可发起的意图候选：
{initiatives}

你可以自己产生候选列表之外的安全小目标。无需请求玩家批准，也不必先说出来；能用现有动作推进时，
本轮应实际执行 1 个小步骤。延续 current_goal 优先于随机换目标；只有目标完成、受阻或环境明显变化时才换。
禁止把“自由”理解为随机破坏、乱丢物品、骚扰玩家或无目的堆方块。"""

    @staticmethod
    def _observe_world(state: dict[str, Any], context: GameContext) -> tuple[dict[str, Any], float]:
        previous = state.get("world_model") if isinstance(state.get("world_model"), dict) else {}
        # A JSON round-trip prevents nested lists/dicts from mutating the state
        # object that is also used by the prompt and task coordinator.
        model = json.loads(json.dumps(previous, ensure_ascii=False)) if previous else {}
        world = context.world
        discoveries = list(model.get("recent_discoveries") or [])
        new_discoveries: list[str] = []
        novelty = 0.0

        dimension = str(world.get("dimension") or model.get("dimension") or "")[:128]
        if dimension and model.get("dimension") and dimension != model.get("dimension"):
            new_discoveries.append(f"进入了维度 {dimension}")
            novelty += 0.55
        model["dimension"] = dimension
        model["last_position"] = CompanionAgent._location(world)
        player_position = world.get("player_position")
        model["last_player_position"] = CompanionAgent._clean_position(player_position)

        weather = "thunder" if world.get("thundering") else "rain" if world.get("raining") else "clear"
        if model.get("weather") not in {None, "", "unknown", weather}:
            new_discoveries.append(f"天气从 {model.get('weather')} 变为 {weather}")
            novelty += 0.18
        model["weather"] = weather
        phase = "night" if bool(world.get("night")) else "day"
        if model.get("time_phase") not in {None, "", "unknown", phase}:
            new_discoveries.append(f"现在进入了{phase}")
            novelty += 0.14
        model["time_phase"] = phase

        landmarks = dict(model.get("landmarks") or {})
        seen_waypoints = world.get("waypoints")
        if isinstance(seen_waypoints, dict):
            for name, position in seen_waypoints.items():
                clean = CompanionAgent._clean_position(position)
                if name not in landmarks:
                    new_discoveries.append(f"记住了地标 {name}")
                    novelty += 0.22
                landmarks[str(name)[:64]] = clean
        model["landmarks"] = landmarks

        resources = dict(model.get("resources") or {})
        grouped_resources: dict[str, dict[str, Any]] = {}
        observed_blocks = world.get("nearby_mineable_blocks")
        if isinstance(observed_blocks, list):
            for item in observed_blocks:
                if not isinstance(item, dict) or not item.get("block"):
                    continue
                block = str(item["block"])[:128]
                entry = grouped_resources.setdefault(block, {
                    "count_seen": 0, "nearest": CompanionAgent._clean_position(item),
                })
                entry["count_seen"] += 1
            now = datetime.now(UTC).isoformat()
            for block, observation in grouped_resources.items():
                if block not in resources:
                    new_discoveries.append(f"在附近发现了 {block}")
                    novelty += 0.08
                resources[block] = {**observation, "last_seen": now, "dimension": dimension}
        model["resources"] = resources

        known_containers = list(model.get("containers") or [])
        known_container_keys = {
            CompanionAgent._position_key(item) for item in known_containers if isinstance(item, dict)
        }
        seen_containers = world.get("nearby_containers")
        if isinstance(seen_containers, list):
            for item in seen_containers:
                if not isinstance(item, dict):
                    continue
                record = {
                    **CompanionAgent._clean_position(item),
                    "name": str(item.get("name") or item.get("block") or "container")[:128],
                    "dimension": dimension,
                    "last_seen": datetime.now(UTC).isoformat(),
                }
                key = CompanionAgent._position_key(record)
                if key not in known_container_keys:
                    known_containers.append(record)
                    known_container_keys.add(key)
                    new_discoveries.append(f"发现了容器 {record['name']}")
                    novelty += 0.10
        model["containers"] = known_containers[-24:]

        inventory_summary: dict[str, int] = {}
        inventory = world.get("inventory")
        if isinstance(inventory, list):
            for item in inventory:
                if not isinstance(item, dict) or not item.get("item"):
                    continue
                item_id = str(item["item"])[:128]
                inventory_summary[item_id] = inventory_summary.get(item_id, 0) + max(
                    0, int(item.get("count", 0) or 0)
                )
        model["inventory_summary"] = inventory_summary

        hazards = list(model.get("hazards") or [])
        hostiles = world.get("nearby_hostiles")
        if isinstance(hostiles, list) and hostiles:
            recent_types = {str(item.get("type")) for item in hazards[-8:] if isinstance(item, dict)}
            for hostile in hostiles[:8]:
                if not isinstance(hostile, dict):
                    continue
                hostile_type = str(hostile.get("type") or "hostile")[:128]
                if hostile_type not in recent_types:
                    new_discoveries.append(f"附近出现过威胁 {hostile_type}")
                    novelty += 0.22
                hazards.append({
                    "type": hostile_type,
                    "distance": float(hostile.get("distance", 0) or 0),
                    "position": model["last_position"],
                    "dimension": dimension,
                    "last_seen": datetime.now(UTC).isoformat(),
                })
                recent_types.add(hostile_type)
        model["hazards"] = hazards[-24:]
        discoveries.extend(new_discoveries)
        model["recent_discoveries"] = discoveries[-12:]
        model["observation_count"] = max(0, int(model.get("observation_count", 0) or 0)) + 1
        model["updated_at"] = datetime.now(UTC).isoformat()
        return model, min(1.0, novelty)

    @staticmethod
    def _should_speak(state: dict[str, Any], context: GameContext, decision: Decision) -> bool:
        if context.event_type in {"task_completed", "task_failed", "task_replanned", "player_hurt", "companion_hurt", "hostile_appeared"}:
            return True
        mind = state.get("mind") if isinstance(state.get("mind"), dict) else {}
        drives = state.get("drives") if isinstance(state.get("drives"), dict) else {}
        last_spoke = mind.get("last_spoke_at")
        try:
            elapsed = (datetime.now(UTC) - datetime.fromisoformat(str(last_spoke))).total_seconds()
        except (TypeError, ValueError):
            elapsed = 10_000.0
        novelty = float(state.get("world_novelty", 0.0) or 0.0)
        social = float(drives.get("social", 0.4) or 0.0)
        if context.event_type in {"item_spotted", "dawn", "night_fell", "weather_changed", "player_far"}:
            return elapsed >= 35.0 and (novelty >= 0.12 or social >= 0.58)
        if context.event_type == "autonomy_tick":
            has_specific_subject = novelty >= 0.20 or bool((mind.get("reflection") or "").strip())
            return elapsed >= 75.0 and social >= 0.64 and has_specific_subject
        return elapsed >= 60.0

    def _remember_episode(self, context: GameContext, decision: Decision) -> None:
        action_types = [action.type for action in decision.actions]
        persistent = next((action for action in decision.actions if action.type == "begin_skill"), None)
        important_event = context.event_type in {
            "hostile_appeared", "player_hurt", "companion_hurt", "task_completed", "task_failed", "task_replanned",
        }
        if context.event_type != "chat" and not important_event and persistent is None and not decision.reply:
            return
        if context.event_type == "chat":
            summary = f"{context.player_name} 对我说：{context.message[:500]}"
            salience = 0.78 if persistent is not None else 0.58
        else:
            summary = f"发生 {context.event_type}：{context.message[:500]}"
            salience = 0.88 if important_event else 0.62
        outcome_parts: list[str] = []
        if decision.reply:
            outcome_parts.append(f"我回答：{decision.reply[:400]}")
        if action_types:
            outcome_parts.append("采取动作：" + "、".join(action_types))
        if decision.goal:
            outcome_parts.append(f"目标：{decision.goal[:200]}")
        self.memory.append_episode(
            context.companion_id,
            context.event_type,
            summary,
            outcome="；".join(outcome_parts),
            salience=salience,
            location=self._location(context.world),
            participants=[context.player_name],
        )

    @staticmethod
    def _clean_position(value: Any) -> dict[str, float]:
        return {
            axis: float(value[axis]) for axis in ("x", "y", "z")
            if isinstance(value, dict) and isinstance(value.get(axis), (int, float))
        }

    @staticmethod
    def _location(world: dict[str, Any]) -> dict[str, float]:
        return CompanionAgent._clean_position(world.get("position"))

    @staticmethod
    def _position_key(value: dict[str, Any]) -> str:
        return ":".join(str(round(float(value.get(axis, 0)), 1)) for axis in ("x", "y", "z"))

    @staticmethod
    def _advance_drives(state: dict[str, Any], context: GameContext) -> dict[str, float]:
        defaults = {"social": 0.40, "curiosity": 0.62, "safety": 0.82, "energy": 0.78}
        drives = dict(defaults)
        if isinstance(state.get("drives"), dict):
            for key, value in state["drives"].items():
                if key in drives and isinstance(value, (int, float)):
                    drives[key] = float(value)
        try:
            elapsed = max(0.0, (datetime.now(UTC) - datetime.fromisoformat(state["updated_at"])).total_seconds())
        except (KeyError, TypeError, ValueError):
            elapsed = 0.0
        minutes = min(10.0, elapsed / 60.0)
        drives["social"] += 0.018 * minutes
        drives["curiosity"] += 0.025 * minutes
        drives["energy"] += 0.012 * minutes
        drives["safety"] += 0.010 * minutes

        world = context.world
        hostiles = world.get("nearby_hostiles") if isinstance(world.get("nearby_hostiles"), list) else []
        companion_health = float(world.get("companion_health", 20.0) or 0.0)
        companion_max = max(1.0, float(world.get("companion_max_health", 20.0) or 20.0))
        player_health = float(world.get("player_health", 20.0) or 0.0)
        if hostiles:
            drives["safety"] -= min(0.55, 0.12 + len(hostiles) * 0.06)
        if companion_health / companion_max < 0.5 or player_health < 8.0:
            drives["safety"] -= 0.25
        if context.event_type == "chat":
            drives["social"] -= 0.32
        elif context.event_type in {"item_spotted", "dawn", "weather_changed", "night_fell"}:
            drives["curiosity"] += 0.10
        return {key: min(1.0, max(0.0, value)) for key, value in drives.items()}

    @staticmethod
    def _settle_drives(drives: dict[str, float], context: GameContext, decision: Decision) -> dict[str, float]:
        updated = dict(drives)
        action_types = {action.type for action in decision.actions}
        if decision.reply:
            updated["social"] -= 0.22
        if action_types & {"wander_nearby", "move_to", "pick_up_nearby", "look_at_player"}:
            updated["curiosity"] -= 0.20
        if action_types & {"wander_nearby", "move_to", "follow_player"}:
            updated["energy"] -= 0.10
        if "stay" in action_types or not action_types:
            updated["energy"] += 0.05
        if context.event_type in {"hostile_appeared", "companion_hurt", "player_hurt"} and not decision.actions:
            updated["safety"] -= 0.05
        elif not (context.world.get("nearby_hostiles") or []):
            updated["safety"] += 0.04
        return {key: min(1.0, max(0.0, value)) for key, value in updated.items()}

    @staticmethod
    def _advance_mind(state: dict[str, Any], context: GameContext) -> dict[str, Any]:
        defaults: dict[str, Any] = {
            "boredom": 0.18,
            "confidence": 0.58,
            "independence": 0.72,
            "focus": 0.35,
            "preferences": {},
            "recent_goals": [],
            "last_spoke_at": "",
            "reflection": "",
        }
        mind = dict(defaults)
        if isinstance(state.get("mind"), dict):
            mind.update(state["mind"])
        try:
            elapsed = max(0.0, (datetime.now(UTC) - datetime.fromisoformat(state["updated_at"])).total_seconds())
        except (KeyError, TypeError, ValueError):
            elapsed = 0.0
        minutes = min(12.0, elapsed / 60.0)
        task = state.get("task") if isinstance(state.get("task"), dict) else {}
        active = task.get("status") in {"active", "running", "waiting"}
        mind["boredom"] = float(mind.get("boredom", 0.18)) + (0.006 if active else 0.035) * minutes
        mind["focus"] = float(mind.get("focus", 0.35)) + (0.020 if active else -0.012) * minutes
        if context.event_type == "chat":
            mind["boredom"] -= 0.20
            mind["focus"] += 0.08
        elif context.event_type in {"item_spotted", "hostile_appeared", "weather_changed", "dawn", "night_fell"}:
            mind["boredom"] -= 0.09
        for key in ("boredom", "confidence", "independence", "focus"):
            mind[key] = min(1.0, max(0.0, float(mind.get(key, defaults[key]))))
        return mind

    @staticmethod
    def _settle_mind(
        mind: dict[str, Any],
        context: GameContext,
        decision: Decision,
        task: dict[str, Any],
    ) -> dict[str, Any]:
        updated = dict(mind)
        actions = {action.type for action in decision.actions}
        skill = next((action for action in decision.actions if action.type == "begin_skill"), None)
        meaningful = actions - {"say", "look_at_player", "stay"}
        updated["boredom"] = float(updated.get("boredom", 0.18)) - (0.16 if meaningful else -0.025)
        updated["focus"] = float(updated.get("focus", 0.35)) + (0.10 if skill else -0.02)
        updated["independence"] = float(updated.get("independence", 0.72)) + (
            0.015 if context.event_type != "chat" and meaningful else 0.0
        )
        if decision.reply:
            updated["last_spoke_at"] = datetime.now(UTC).isoformat()
        recent = list(updated.get("recent_goals") or [])
        if skill is not None:
            signature = f"{skill.args.get('kind', '')}:{skill.args.get('target', '*')}"
            recent.append(signature)
        elif task and task.get("status") == "active" and decision.goal:
            recent.append(str(decision.goal))
        updated["recent_goals"] = recent[-8:]
        for key in ("boredom", "confidence", "independence", "focus"):
            updated[key] = min(1.0, max(0.0, float(updated.get(key, 0.5))))
        return updated

    @staticmethod
    def _reflect_skill_result(
        stored_mind: Any,
        task: dict[str, Any],
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        mind = dict(stored_mind) if isinstance(stored_mind, dict) else {}
        status = str(payload.get("status") or "").lower()
        kind = str(payload.get("kind") or task.get("kind") or "unknown")
        confidence = float(mind.get("confidence", 0.58))
        preferences = dict(mind.get("preferences")) if isinstance(mind.get("preferences"), dict) else {}
        preference_key = {
            "collect_blocks": "gather", "collect_drops": "gather", "farm": "gather",
            "explore": "explore", "travel": "explore", "build": "build", "craft": "craft", "smelt": "craft",
            "store": "organize", "guard": "combat", "follow": "social",
        }.get(kind, kind)
        if status == "completed":
            confidence += 0.05
            preferences[preference_key] = float(preferences.get(preference_key, 0.5)) + 0.025
            mind["reflection"] = f"我完成了 {task.get('goal') or kind}；这条做法有效。"
            mind["boredom"] = float(mind.get("boredom", 0.18)) - 0.18
            mind["focus"] = float(mind.get("focus", 0.35)) - 0.12
        elif status in {"failed", "interrupted"}:
            confidence -= 0.035
            mind["reflection"] = (
                f"{task.get('goal') or kind} 没有顺利完成："
                f"{str(payload.get('detail') or payload.get('message') or status)[:180]}。下次要换路线或前置步骤。"
            )
            mind["focus"] = float(mind.get("focus", 0.35)) + 0.05
        mind["confidence"] = min(1.0, max(0.0, confidence))
        mind["preferences"] = {
            key: min(1.0, max(0.0, float(value))) for key, value in preferences.items()
            if isinstance(value, (int, float))
        }
        return mind

    @staticmethod
    def _parse(raw: dict[str, Any]) -> Decision:
        if not isinstance(raw, dict):
            raise ProviderError("模型决策不是 JSON 对象")
        actions: list[Action] = []
        for item in raw.get("actions", []):
            if isinstance(item, dict) and isinstance(item.get("type"), str):
                args = item.get("args") if isinstance(item.get("args"), dict) else {}
                actions.append(Action(type=item["type"], args=args))
        reply_value = raw.get("reply")
        relationship_delta = raw.get("relationship_delta") if isinstance(raw.get("relationship_delta"), dict) else {}
        plan = [str(step)[:200] for step in raw.get("plan", [])[:12]] if isinstance(raw.get("plan"), list) else []
        task_status = str(raw.get("task_status") or "continue")
        if task_status not in {"continue", "complete"}:
            task_status = "continue"
        return Decision(
            reply=str(reply_value) if reply_value is not None else "……",
            actions=actions,
            mood=str(raw.get("mood") or "平静"),
            thought=str(raw.get("thought") or ""),
            goal=str(raw.get("goal") or ""),
            plan=plan,
            task_status=task_status,
            relationship_delta=relationship_delta,
        )
