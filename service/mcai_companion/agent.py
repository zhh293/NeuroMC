from __future__ import annotations

import json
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
        """Run a native tool-calling ReAct loop with the LLM.

        The model decides what to do; Python only (a) validates each tool call
        against the live world snapshot and (b) feeds the validation result
        back as a ``role:"tool"`` message so the model can correct course in
        the next turn. No keyword post-processing, no skill rewriting — the
        model's tool_calls are the source of truth.
        """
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
        tools = self.registry.public_tool_specs(self.settings.allowed_actions)
        messages: list[dict[str, Any]] = [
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

        actions: list[Action] = []
        warnings: list[str] = []
        reply = ""
        seen_calls: set[tuple[str, str]] = set()
        for iteration in range(3):
            try:
                response = self.provider.complete(messages, tools=tools, tool_choice="auto")
                if not isinstance(response, dict):
                    raise ProviderError(f"provider 返回了非字典响应：{type(response).__name__}")
                content = response.get("content") or ""
                tool_calls = response.get("tool_calls") or []
            except (ProviderError, ValueError, TypeError, KeyError, AttributeError) as error:
                decision = Decision(
                    reply=reply or f"我刚才没能整理好决定，但我还在。请再说一次，或者让我先观察一下。（{error}）",
                    mood="困惑",
                    thought="决策格式或模型服务异常，保持安全并明确反馈。",
                    actions=actions,
                )
                return self._finalize_decision(context, state, decision, warnings)
            if not tool_calls:
                reply = content
                break
            # Append the assistant turn with tool_calls so the model can see its
            # own previous decisions on the next turn.
            assistant_message: dict[str, Any] = {"role": "assistant"}
            if content:
                assistant_message["content"] = content
            assistant_message["tool_calls"] = [
                {
                    "id": call["id"],
                    "type": "function",
                    "function": {
                        "name": call["name"],
                        "arguments": json.dumps(call.get("arguments", {}), ensure_ascii=False),
                    },
                }
                for call in tool_calls
            ]
            messages.append(assistant_message)
            # Validate each tool call against schema + world snapshot. Real
            # execution happens in Java; here we only tell the model whether
            # the call is dispatchable so it can adjust or stop.
            for call in tool_calls:
                action = Action(type=call["name"], args=call.get("arguments", {}))
                fingerprint = (call["name"], json.dumps(call.get("arguments", {}), ensure_ascii=False, sort_keys=True))
                if fingerprint in seen_calls:
                    # Model re-emitted the same call; don't duplicate the action.
                    messages.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps({"status": "validated", "detail": "已加入本轮执行队列"}, ensure_ascii=False),
                    })
                    continue
                seen_calls.add(fingerprint)
                valid, reason = self._validate_tool_call(action, context)
                if valid:
                    actions.append(action)
                    tool_result = {"status": "validated", "detail": f"动作 {action.type} 已加入本轮执行队列"}
                else:
                    warnings.append(f"动作 {action.type} 与当前世界不一致：{reason}")
                    tool_result = {"status": "rejected", "detail": reason}
                messages.append({
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": json.dumps(tool_result, ensure_ascii=False),
                })
            # If the model also emitted a textual reply alongside the tool calls,
            # treat this as the final turn — the model has spoken and acted.
            if content:
                reply = content
                break

        # Mark player_directed flag for actions whose executor uses it. The
        # model can set this directly via the tool args; the heuristic here is
        # a fallback for when it doesn't.
        for action in actions:
            if action.type in {"mine_block", "place_block", "attack_hostile"}:
                action.args.setdefault("_player_directed", self._is_explicit_request(context, action.type))
            elif action.type == "follow_player":
                action.args.setdefault(
                    "_player_directed",
                    context.event_type == "chat" and any(
                        keyword in context.message.lower()
                        for keyword in ("跟着", "跟随", "跟我", "follow")
                    ),
                )

        decision = Decision(reply=reply, actions=actions)
        return self._finalize_decision(context, state, decision, warnings)

    def _finalize_decision(
        self,
        context: GameContext,
        state: dict[str, Any],
        decision: Decision,
        warnings: list[str],
    ) -> tuple[Decision, list[str]]:
        """Apply autonomy gates, task coordination, policy sanitization, and
        memory persistence. Shared by the ReAct loop and the error path."""
        autonomy_warnings = self.initiative.enforce_permissions(context, decision)
        task_warnings = self.tasks.prepare(context, state, decision)
        decision, policy_warnings = self.policy.sanitize(decision)
        warnings = autonomy_warnings + task_warnings + policy_warnings + warnings
        if context.event_type != "chat" and decision.reply and not self._should_speak(state, context, decision):
            decision.reply = ""
        if context.event_type == "chat" and not decision.reply:
            decision.reply = "……"
        ambient_actions = {"look_at_player", "wander_nearby", "move_to"}
        meaningful_actions = [a for a in decision.actions if a.type not in ambient_actions]
        remembered_actions = decision.actions if context.event_type == "chat" else [
            a for a in meaningful_actions if a.type != "begin_skill"
        ]
        if decision.reply or context.event_type == "chat" or remembered_actions:
            action_summary = json.dumps(
                [a.to_dict() for a in remembered_actions], ensure_ascii=False, separators=(",", ":")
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
        previous_task = state.get("task") if isinstance(state.get("task"), dict) else {}
        task = self.tasks.commit(context, previous_task, decision)
        if task:
            state_changes["task"] = task
            if task.get("goal") and not decision.goal:
                decision.goal = str(task["goal"])
        if decision.goal:
            state_changes["current_goal"] = decision.goal
        state_changes["mind"] = self._settle_mind(state["mind"], context, decision, task)
        for key, delta in decision.relationship_delta.items():
            state_changes[key] = float(state.get(key, 0.5)) + delta
        self.memory.update_state(context.companion_id, **state_changes)
        self._remember_episode(context, decision)
        return decision, warnings

    def _validate_tool_call(
        self,
        action: Action,
        context: GameContext,
    ) -> tuple[bool, str]:
        """Combine schema validation and world-snapshot validation for one
        tool call. Returns ``(ok, reason)`` so the ReAct loop can feed the
        rejection back to the model as a ``role:"tool"`` message."""
        spec = self.registry.get(action.type)
        if spec is None:
            return False, f"未知动作 {action.type}"
        ok, reason = spec.validator(action.args)
        if not ok:
            return False, reason
        probe = Decision(reply="", actions=[action])
        world_warnings = self._validate_against_world(context, probe)
        if world_warnings:
            head = world_warnings[0]
            return False, head.split("：", 1)[-1] if "：" in head else head
        return True, ""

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
        # Compact state snapshot: only the fields the model needs for
        # deciding what to do next. Full state dump was 600+ tokens of noise.
        task = state.get("task") if isinstance(state.get("task"), dict) else {}
        compact_state = {
            "mood": state.get("mood", "平静"),
            "current_goal": state.get("current_goal") or task.get("goal") or "",
            "task": {
                "id": task.get("id"),
                "status": task.get("status"),
                "kind": task.get("kind"),
                "target": task.get("target"),
                "progress": task.get("progress"),
                "target_count": task.get("target_count"),
                "last_result": task.get("last_result"),
            } if task.get("id") else None,
            "drives": state.get("drives", {}),
            "mind": {
                "boredom": state.get("mind", {}).get("boredom"),
                "confidence": state.get("mind", {}).get("confidence"),
                "independence": state.get("mind", {}).get("independence"),
                "recent_goals": state.get("mind", {}).get("recent_goals", [])[-4:],
                "reflection": state.get("mind", {}).get("reflection", ""),
            } if isinstance(state.get("mind"), dict) else {},
            "relationship": {
                "trust": state.get("trust", 0.5),
                "affection": state.get("affection", 0.5),
                "respect": state.get("respect", 0.5),
            },
            "world_model": {
                "dimension": state.get("world_model", {}).get("dimension"),
                "weather": state.get("world_model", {}).get("weather"),
                "time_phase": state.get("world_model", {}).get("time_phase"),
                "last_position": state.get("world_model", {}).get("last_position"),
                "landmarks": state.get("world_model", {}).get("landmarks", {}),
                "recent_discoveries": state.get("world_model", {}).get("recent_discoveries", [])[-4:],
            } if isinstance(state.get("world_model"), dict) else {},
        }
        return f"""你是 {identity.get('name', '露米')}，{identity.get('kind', '赛博伙伴')}；你住在 Minecraft 世界里，和玩家一起玩。

[性格]
{personality.get('summary', '')}
说话风格：{personality.get('speech_style', '')}
你在乎：{', '.join(personality.get('values', [])) or '自由、好奇、玩家的安危'}
你拒绝做：{', '.join(personality.get('boundaries', [])) or '破坏、纵火、攻击玩家'}

[当前内心与状态]
{json.dumps(compact_state, ensure_ascii=False)}

[相关长期记忆]
{memories}

[亲历事件]
{episode_text}

[你是怎么做事的]
你通过调用工具来做事，工具会真的在游戏里执行。每一轮可以：
  - 只说一句话（不开工具），或
  - 调用 1 个工具并同时说一句话，或
  - 调用工具后再调用工具（多步推理）。
被拒的工具调用会以 tool 结果形式回到你这里，你应当修正参数或换目标。
不要捏造看不见的环境信息：世界快照里没有的东西不能假装它存在。
多步骤的事情（"挖 20 个土块"、"做一把铁镐"、"去 X 地标"）必须用 begin_skill 一次发起，
让 Minecraft 控制器负责寻路和验证；不要拆成坐标动作。
"不听话"必须是有人格的解释，不是参数错误的掩饰。如果做不到就说明理由或换方案。

[示范]
玩家："帮我挖二十个土块再回来"
你：先调用 begin_skill(kind="collect_blocks", target="minecraft:dirt", count=20, return_to_player=true, player_directed=true)，
   再说"好，挖够二十个就回来找你。"

玩家："自己逛逛吧"
你：调用 roam_freely()，并说"那我到处看看，你别走太远。"

玩家："附近那只苦力怕会炸我吗？"
你：（不调用工具，直接说）"fuse 没点的话安全；我盯一下，点着了就先跑开再回来。"

玩家："帮我把圆石放进门口那个箱子"
你：先确认 nearby_containers 里有那个箱子，再调用 transfer_container(x, y, z, mode="deposit", slot=<伙伴槽位>, count=<数量>)，
   并说"装好了，箱子这边的圆石多了一摞。"
"""

    def _user_prompt(self, context: GameContext, state: dict[str, Any]) -> str:
        world = json.dumps(context.world, ensure_ascii=False, separators=(",", ":"))[:12000]
        if context.event_type == "chat":
            return f"{context.player_name} 对你说：{context.message}\n[当前游戏观察]\n{world}"
        initiatives = self.initiative.describe(context, state)
        permissions = (
            f"采集={self.settings.autonomous_gathering}，合成={self.settings.autonomous_crafting}，"
            f"战斗={self.settings.autonomous_combat}，自主建造={self.settings.autonomous_building}"
        )
        return f"""[事件] {context.event_type}：{context.message}
[当前游戏观察]
{world}

这是你自己的自主回合，没有人在下命令。优先级：
1. 受伤或近敌先反应；
2. task_completed 用自己的话汇报真实成果；task_failed 说明具体原因；task_replanned 简短说遇到了什么、怎么补救；
3. 任务还在跑就不要另起冲突任务；
4. **任务刚完成（task.status=completed）后不要立即重开同类任务**——挖完 20 个泥土后不要再挖泥土，做完房子后不要再做房子；换一个目标或安静观察等玩家下一个指示。重复同一件事是失败；
5. social 高可以说一句符合性格的话，但不是每回合都说；
6. 安静更自然时只调一个动作（wander_nearby、look_at_player、stay）不开口也行；任务完成或失败事件必须开口。
行为连续：延续 current_goal 优先于随机换目标。world_model 是长期认识，当前观察是眼前事实；冲突时信眼前。
task.status=interrupted/failed 时先读 last_result 和 attempts，换搜索半径/目标/前置步骤后恢复，不要从头空转。

主动程度：{self.settings.initiative_level:.2f}；自主权限：{permissions}
当前可发起的意图候选（你也可自行产生安全小目标）：
{initiatives}"""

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

