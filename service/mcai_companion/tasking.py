from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from .models import Action, Decision, GameContext


ACTIVE_STATUSES = {"active", "running", "waiting", "interrupted"}
FINAL_STATUSES = {"completed", "failed", "cancelled"}


class TaskCoordinator:
    """Bridges language-model intentions and long-running in-game skills.

    The model chooses a semantic objective.  Minecraft owns navigation and the
    high-frequency execution loop.  This coordinator gives both sides one
    durable task identity and never treats "started moving" as completion.
    """

    _STOP_CUES = (
        "停下", "停下任务", "停止任务", "取消任务", "别做了", "别挖", "别采", "别捡", "别跟着我", "别跟了", "不用弄了", "算了",
        "cancel task", "stop task",
    )

    def prepare(self, context: GameContext, state: dict[str, Any], decision: Decision) -> list[str]:
        warnings: list[str] = []
        active = state.get("task") if isinstance(state.get("task"), dict) else {}
        game_skill = context.world.get("active_skill") if isinstance(context.world.get("active_skill"), dict) else {}

        if active.get("status") in {"active", "running", "waiting"} \
            and not active.get("id") and not active.get("kind"):
            active["status"] = "interrupted"
            active["last_result"] = "旧版任务缺少任务 ID 和技能类型，已解除占用并允许重新规划"
            active["updated_at"] = self._now()
            warnings.append("已迁移一个缺少身份信息的旧版任务，不再让它阻塞自主决策")

        if context.event_type == "chat" and self._contains(context.message, self._STOP_CUES):
            decision.actions = [
                action for action in decision.actions
                if action.type not in {"begin_skill", "mine_block", "pick_up_nearby", "move_to"}
            ]
            if not any(action.type == "cancel_skill" for action in decision.actions):
                decision.actions.insert(0, Action("cancel_skill", {}))
            decision.goal = "停止当前任务"
            decision.plan = []
            decision.task_status = "complete"
            return warnings

        # Player-issued craft requests expand into prerequisite sub-tasks here so
        # the LLM only needs to express the high-level goal ("craft iron_pickaxe")
        # and the coordinator owns the dependency chain.
        if context.event_type == "chat":
            self._expand_craft_project(context, decision)
        # Suppress the LLM re-emitting a skill whose kind+target just finished
        # within the last minute. Without this guard, an autonomy_tick after
        # "挖二十个土块" completes would re-mine dirt forever.
        self._suppress_recently_completed_repeat(active, decision, warnings, context)
        if active.get("status") == "queued" and self._is_resumable(active):
            decision.actions = [
                action for action in decision.actions
                if action.type not in {
                    "begin_skill", "wander_nearby", "move_to", "mine_block", "craft_item",
                    "craft_basic", "use_furnace", "pick_up_nearby", "farm_block",
                    "place_block", "build_blueprint", "transfer_container", "sort_container",
                    "go_to_waypoint", "explore_route", "follow_player", "attack_hostile",
                }
            ]
            args = dict(active.get("parameters") or {})
            args["task_id"] = str(active.get("id") or uuid.uuid4())
            args["resume_progress"] = max(0, int(args.get("resume_progress", 0) or 0))
            decision.actions.insert(0, Action("begin_skill", args))
            decision.goal = str(active.get("goal") or self.describe_skill(args))
            decision.plan = list(active.get("steps") or self.plan_for(args))
            warnings.append(
                "任务遇到阻碍后已经生成补救步骤，正在保留原目标继续执行"
                if context.event_type == "task_replanned"
                else "项目的上一步已经完成，正在自动推进下一个前置任务"
            )
        elif game_skill.get("status") in {"running", "waiting", "starting"}:
            before = len(decision.actions)
            decision.actions = [action for action in decision.actions if action.type != "begin_skill"]
            if len(decision.actions) != before:
                warnings.append("已有持续技能正在执行，本轮保留原目标而不启动冲突任务")
        elif active.get("status") in {"active", "running", "waiting"} and self._is_resumable(active):
            # The service task is durable while Minecraft's controller is in-memory.
            # If a world/server restart loses the controller, resume the same task id
            # instead of asking the language model to reconstruct it from scratch.
            decision.actions = [
                action for action in decision.actions
                if action.type not in {"begin_skill", "wander_nearby", "move_to"}
            ]
            args = dict(active.get("parameters") or {})
            args.update({
                "kind": active.get("kind", args.get("kind", "explore")),
                "target": active.get("target", args.get("target", "*")),
                "count": max(1, int(active.get("target_count", args.get("count", 1)) or 1)),
                "task_id": str(active.get("id") or args.get("task_id") or uuid.uuid4()),
                "resume_progress": max(0, int(active.get("progress", 0) or 0)),
            })
            decision.actions.insert(0, Action("begin_skill", args))
            decision.goal = str(active.get("goal") or self.describe_skill(args))
            decision.plan = list(active.get("steps") or self.plan_for(args))
            warnings.append("检测到未完成任务但游戏控制器已丢失，正在恢复同一任务")

        for action in decision.actions:
            if action.type == "begin_skill":
                self._normalize_skill(action, context.event_type == "chat")
                if not decision.goal:
                    decision.goal = self.describe_skill(action.args)
                if not decision.plan:
                    decision.plan = self.plan_for(action.args)
        return warnings

    def commit(self, context: GameContext, previous: dict[str, Any], decision: Decision) -> dict[str, Any]:
        task = dict(previous) if isinstance(previous, dict) else {}
        cancel = next((item for item in decision.actions if item.type == "cancel_skill"), None)
        if cancel is not None:
            task.update({
                "status": "cancelled",
                "last_result": "玩家或伙伴取消了当前持续技能",
                "updated_at": self._now(),
            })
            return task

        started = next((item for item in decision.actions if item.type == "begin_skill"), None)
        if started is not None:
            project_queue = started.args.pop("_project_queue", [])
            if not isinstance(project_queue, list):
                project_queue = []
            project_queue = [item for item in project_queue[:24] if isinstance(item, dict)]
            task_id = str(started.args.get("task_id") or uuid.uuid4())[:64]
            started.args["task_id"] = task_id
            target_count = int(started.args.get("count", 1))
            if task_id and task_id == str(task.get("id") or ""):
                task.update({
                    "goal": decision.goal or task.get("goal") or self.describe_skill(started.args),
                    "status": "active",
                    "kind": str(started.args.get("kind", task.get("kind", ""))),
                    "target": str(started.args.get("target", task.get("target", "*"))),
                    "parameters": dict(started.args),
                    "steps": decision.plan or task.get("steps") or self.plan_for(started.args),
                    "target_count": target_count,
                    "last_result": "正在恢复 Minecraft 持续技能，保留既有进度",
                    "updated_at": self._now(),
                })
                return task
            return {
                "id": task_id,
                "goal": decision.goal or self.describe_skill(started.args),
                "source": "player" if context.event_type == "chat" else "self",
                "priority": 90 if context.event_type == "chat" else 45,
                "status": "active",
                "kind": str(started.args.get("kind", "")),
                "target": str(started.args.get("target", "*")),
                "parameters": dict(started.args),
                "queue": project_queue,
                "history": [],
                "steps": decision.plan or self.plan_for(started.args),
                "step_index": 0,
                "progress": 0,
                "target_count": target_count,
                "attempts": 0,
                "recovery_counts": {},
                "last_result": "等待 Minecraft 技能控制器确认启动",
                "created_at": self._now(),
                "updated_at": self._now(),
            }

        if decision.task_status == "complete" and task:
            task.update({"status": "completed", "last_result": decision.thought, "updated_at": self._now()})
            return task
        if decision.plan:
            if task.get("goal") != decision.goal or task.get("status") in {"idle", *FINAL_STATUSES}:
                return {
                    "id": str(uuid.uuid4()),
                    "goal": decision.goal,
                    "source": "player" if context.event_type == "chat" else "self",
                    "priority": 80 if context.event_type == "chat" else 40,
                    "status": "active",
                    "kind": "atomic_plan",
                    "target": "",
                    "parameters": {},
                    "queue": [],
                    "history": [],
                    "steps": decision.plan,
                    "step_index": 0,
                    "progress": 0,
                    "target_count": len(decision.plan),
                    "attempts": 0,
                    "recovery_counts": {},
                    "last_result": "",
                    "created_at": self._now(),
                    "updated_at": self._now(),
                }
            task["status"] = "active"
            task["updated_at"] = self._now()
        return task

    def apply_skill_result(
        self,
        task: dict[str, Any],
        payload: dict[str, Any],
        world: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        updated = dict(task)
        incoming_id = str(payload.get("task_id") or payload.get("id") or "")
        current_id = str(updated.get("id") or "")
        if incoming_id and current_id and incoming_id != current_id:
            return updated

        status = str(payload.get("status") or "").lower()
        if status not in {"starting", "running", "waiting", "completed", "failed", "cancelled", "interrupted"}:
            return updated
        normalized = "running" if status == "starting" else status
        updated["status"] = normalized
        if incoming_id:
            updated["id"] = incoming_id
        if payload.get("kind"):
            updated["kind"] = str(payload["kind"])[:64]
        if isinstance(payload.get("progress"), (int, float)):
            updated["progress"] = max(0, int(payload["progress"]))
        if isinstance(payload.get("target_count"), (int, float)):
            updated["target_count"] = max(1, int(payload["target_count"]))
        if normalized == "completed" and isinstance(updated.get("queue"), list) and updated["queue"]:
            # Never mutate the nested queue owned by the caller's state snapshot.
            updated["queue"] = [dict(item) for item in updated["queue"] if isinstance(item, dict)]
            detail = str(payload.get("detail") or payload.get("message") or status)[:500]
            history = list(updated.get("history") or [])
            history.append(f"{updated.get('kind', '')}:{updated.get('target', '')} -> {detail}")
            next_args = dict(updated["queue"].pop(0))
            updated.update({
                "status": "queued",
                "kind": str(next_args.get("kind", ""))[:64],
                "target": str(next_args.get("target", "*"))[:128],
                "parameters": next_args,
                "progress": 0,
                "target_count": max(1, int(next_args.get("count", 1) or 1)),
                "step_index": min(
                    len(updated.get("steps", [])), int(updated.get("step_index", 0) or 0) + 1
                ),
                "history": history[-16:],
                "last_result": f"子任务完成，等待推进：{detail}",
                "updated_at": self._now(),
            })
            return updated
        if normalized == "completed":
            updated["step_index"] = len(updated.get("steps", []))
            updated["progress"] = max(int(updated.get("progress", 0)), int(updated.get("target_count", 1)))
        elif normalized in {"failed", "interrupted"}:
            updated["attempts"] = int(updated.get("attempts", 0)) + 1
            detail = str(payload.get("detail") or payload.get("message") or status)[:500]
            recovery_counts = dict(updated.get("recovery_counts") or {})
            recovery_key = f"{updated.get('kind', '')}:{updated.get('target', '')}"
            recovery_attempt = max(0, int(recovery_counts.get(recovery_key, 0) or 0))
            recovery = self._recovery_steps(updated, detail, world or {}) if recovery_attempt < 2 else []
            if recovery:
                recovery_counts[recovery_key] = recovery_attempt + 1
                old_queue = [
                    dict(item) for item in updated.get("queue", [])
                    if isinstance(item, dict)
                ]
                combined = (recovery + old_queue)[:24]
                first = dict(combined.pop(0))
                history = list(updated.get("history") or [])
                history.append(
                    f"{updated.get('kind', '')}:{updated.get('target', '')} -> 失败并重规划：{detail}"
                )
                completed_count = min(
                    len(updated.get("steps", [])), max(0, int(updated.get("step_index", 0) or 0))
                )
                completed_steps = list(updated.get("steps", []))[:completed_count]
                future_steps = [self.describe_skill(item) for item in [first, *combined]]
                updated.update({
                    "status": "queued",
                    "kind": str(first.get("kind", ""))[:64],
                    "target": str(first.get("target", "*"))[:128],
                    "parameters": first,
                    "queue": combined,
                    "progress": max(0, int(first.get("resume_progress", 0) or 0)),
                    "target_count": max(1, int(first.get("count", 1) or 1)),
                    "steps": (completed_steps + future_steps)[:24],
                    "step_index": completed_count,
                    "history": history[-16:],
                    "recovery_counts": recovery_counts,
                    "last_result": f"子任务失败后已自动重规划（第 {recovery_attempt + 1}/2 次）：{detail}",
                    "updated_at": self._now(),
                })
                return updated
        updated["last_result"] = str(payload.get("detail") or payload.get("message") or status)[:500]
        updated["updated_at"] = self._now()
        return updated

    def _recovery_steps(
        self, task: dict[str, Any], detail: str, world: dict[str, Any],
    ) -> list[dict[str, Any]]:
        kind = str(task.get("kind") or "")
        target = str(task.get("target") or "*")
        target_count = max(1, int(task.get("target_count", 1) or 1))
        progress = max(0, int(task.get("progress", 0) or 0))
        current = dict(task.get("parameters") or {})
        current.update({
            "kind": kind, "target": target, "count": target_count,
            "radius": max(2.0, min(48.0, float(current.get("radius", 24) or 24))),
            "return_to_player": bool(current.get("return_to_player", False)),
            "player_directed": bool(current.get("player_directed", task.get("source") == "player")),
        })
        lowered = detail.lower()
        if kind == "collect_blocks":
            current["radius"] = min(48.0, max(12.0, float(current["radius"]) * 1.5))
            current["resume_progress"] = min(progress, target_count - 1)
            return [current]
        if kind == "collect_drops":
            current["radius"] = min(48.0, max(10.0, float(current["radius"]) * 1.5))
            current["resume_progress"] = min(progress, target_count - 1)
            return [current]
        if kind == "craft":
            remaining = max(1, target_count - progress)
            return self._craft_project(target, remaining, world)
        if kind == "place":
            if any(word in lowered for word in ("背包", "没有可放置", "missing", "inventory")):
                preparation = self._craft_project(target, 1, world)
                return [*preparation, current]
            current["radius"] = min(48.0, max(12.0, float(current["radius"]) * 1.5))
            return [current]
        if kind == "smelt":
            remaining = max(1, target_count - progress)
            current["count"] = remaining
            current["resume_progress"] = 0
            if any(word in lowered for word in ("没有找到熔炉", "没有熔炉", "furnace")):
                furnace = self._craft_project("minecraft:furnace", 1, world)
                place = {
                    "kind": "place", "target": "minecraft:furnace", "count": 1,
                    "radius": 12, "return_to_player": False,
                    "player_directed": bool(current["player_directed"]),
                }
                return [*furnace, place, current]
            if any(word in lowered for word in ("燃料", "fuel")):
                gather = {
                    "kind": "collect_blocks", "target": "coal_ore", "count": 1,
                    "radius": 36, "return_to_player": False,
                    "player_directed": bool(current["player_directed"]),
                }
                return [gather, current]
            if any(word in lowered for word in ("原料", "raw", "input")):
                ore = "iron_ore" if "iron" in target else "gold_ore" if "gold" in target else target
                gather = {
                    "kind": "collect_blocks", "target": ore, "count": remaining,
                    "radius": 36, "return_to_player": False,
                    "player_directed": bool(current["player_directed"]),
                }
                return [gather, current]
            current["radius"] = min(48.0, max(30.0, float(current["radius"]) * 1.5))
            return [current]
        if kind in {"store", "farm", "build", "travel"}:
            current["radius"] = min(48.0, max(12.0, float(current["radius"]) * 1.5))
            return [current]
        return []

    @staticmethod
    def _suppress_recently_completed_repeat(
        active: dict[str, Any],
        decision: Decision,
        warnings: list[str],
        context: GameContext,
    ) -> None:
        """If the model emits a ``begin_skill`` with the same kind+target as a
        task that just completed within 60 seconds (and the user did NOT just
        ask for it again), strip it out. This stops the "挖二十个泥土" loop
        where every autonomy_tick re-emits the same skill after completion.

        Player chat requests with matching keywords bypass the guard — the
        user explicitly asking again overrides the cooldown.
        """
        if active.get("status") not in {"completed", "cancelled", "failed", "interrupted"}:
            return
        previous_kind = str(active.get("kind") or "").lower()
        previous_target = str(active.get("target") or "").lower()
        if not previous_kind:
            return
        updated_at = str(active.get("updated_at") or "")
        try:
            from datetime import UTC, datetime
            then = datetime.fromisoformat(updated_at)
            if then.tzinfo is None:
                then = then.replace(tzinfo=UTC)
            elapsed = (datetime.now(UTC) - then).total_seconds()
        except (TypeError, ValueError):
            return
        if elapsed > 60.0:
            return
        # Player explicitly asked for the same thing again → honor it.
        text = context.message.lower()
        if context.event_type == "chat" and any(
            cue in text for cue in ("再来", "再做", "继续", "再挖", "再捡", "again", "more")
        ):
            return
        kept: list[Action] = []
        for action in decision.actions:
            if action.type == "begin_skill":
                kind = str(action.args.get("kind", "")).lower()
                target = str(action.args.get("target", "")).lower()
                if kind == previous_kind and target == previous_target:
                    warnings.append(
                        f"上一轮 {previous_kind}:{previous_target} 刚在 {int(elapsed)} 秒前结束，"
                        "避免立即重开同类任务；已暂停本轮重复，等待玩家新指示或自主换目标"
                    )
                    continue
            kept.append(action)
        decision.actions = kept

    def _expand_craft_project(self, context: GameContext, decision: Decision) -> None:
        skill_action = next((a for a in decision.actions if a.type == "begin_skill"), None)
        if skill_action is None or skill_action.args.get("kind") != "craft":
            return
        target = str(skill_action.args.get("target", "")).lower()
        # Planks, sticks, torches, crafting_table are atomic enough that the
        # model can emit them directly without a prerequisite chain.
        if not target.startswith("minecraft:") or target in {
            "minecraft:oak_planks", "minecraft:stick", "minecraft:crafting_table",
            "minecraft:torch",
        }:
            return
        count = max(1, int(skill_action.args.get("count", 1) or 1))
        project = self._craft_project(target, count, context.world)
        if len(project) <= 1:
            return
        first = dict(project[0])
        queue = [dict(item) for item in project[1:] if isinstance(item, dict)]
        skill_action.args.update({
            "kind": str(first.get("kind", "craft")),
            "target": str(first.get("target", target)),
            "count": max(1, int(first.get("count", 1) or 1)),
            "radius": max(2.0, min(48.0, float(first.get("radius", 16) or 16))),
            "return_to_player": bool(first.get("return_to_player", False)),
            "player_directed": True,
            "_project_queue": queue,
        })
        if not decision.goal:
            decision.goal = f"完成制作项目：{count} 批 {target}"
        if not decision.plan:
            decision.plan = [self.describe_skill(item) for item in project]

    def _normalize_skill(self, action: Action, player_directed: bool) -> None:
        args = action.args
        args["kind"] = str(args.get("kind") or "explore")
        args["target"] = str(args.get("target") or "*")[:128].lower()
        args["count"] = min(256, max(1, int(args.get("count", 1) or 1)))
        args["radius"] = min(48.0, max(2.0, float(args.get("radius", 24) or 24)))
        args["return_to_player"] = bool(args.get("return_to_player", False))
        args["player_directed"] = bool(args.get("player_directed", player_directed))

    @classmethod
    def _craft_project(
        cls,
        target: str,
        requested_count: int,
        world: dict[str, Any],
    ) -> list[dict[str, Any]]:
        def skill(kind: str, item: str, count: int, radius: int = 16) -> dict[str, Any]:
            return {
                "kind": kind, "target": item, "count": max(1, min(256, count)),
                "radius": radius, "return_to_player": False, "player_directed": True,
            }

        inventory: dict[str, int] = {}
        for item in world.get("inventory", []) if isinstance(world.get("inventory"), list) else []:
            if isinstance(item, dict) and item.get("item"):
                item_id = str(item["item"])
                inventory[item_id] = inventory.get(item_id, 0) + max(0, int(item.get("count", 0) or 0))
        equipment = world.get("equipment")
        if isinstance(equipment, dict):
            for equipped in equipment.values():
                if isinstance(equipped, dict) and equipped.get("item"):
                    item_id = str(equipped["item"])
                    inventory[item_id] = inventory.get(item_id, 0) + max(1, int(equipped.get("count", 1) or 1))

        def total(fragment: str) -> int:
            return sum(count for item_id, count in inventory.items() if fragment in item_id)

        furnaces = world.get("nearby_furnaces") if isinstance(world.get("nearby_furnaces"), list) else []
        crafting_tables = (
            world.get("nearby_crafting_tables")
            if isinstance(world.get("nearby_crafting_tables"), list) else []
        )
        steps: list[dict[str, Any]] = []
        batches = max(1, requested_count)

        def prepare_planks(required: int) -> None:
            missing = max(0, required - total("planks"))
            if missing <= 0:
                return
            log_batches = (missing + 3) // 4
            missing_logs = max(0, log_batches - total("_log"))
            if missing_logs > 0:
                steps.append(skill("collect_blocks", "_log", missing_logs, 28))
            steps.append(skill("craft", "minecraft:oak_planks", log_batches, 8))

        def ensure_crafting_table(extra_planks: int = 0) -> int:
            if crafting_tables:
                return extra_planks
            if total("crafting_table") <= 0:
                extra_planks += 4
            return extra_planks

        def append_crafting_table() -> None:
            if crafting_tables:
                return
            if total("crafting_table") <= 0:
                steps.append(skill("craft", "minecraft:crafting_table", 1, 8))
            steps.append(skill("place", "minecraft:crafting_table", 1, 8))

        if target == "minecraft:oak_planks":
            missing_logs = max(0, batches - total("_log"))
            if missing_logs > 0:
                steps.append(skill("collect_blocks", "_log", missing_logs, 28))
            steps.append(skill("craft", target, batches, 8))
            return steps
        if target == "minecraft:stick":
            prepare_planks(2 * batches)
            steps.append(skill("craft", target, batches, 8))
            return steps
        if target == "minecraft:crafting_table":
            prepare_planks(4 * batches)
            steps.append(skill("craft", target, batches, 8))
            return steps
        if target == "minecraft:furnace":
            pickaxe_ids = (
                "minecraft:wooden_pickaxe", "minecraft:stone_pickaxe", "minecraft:iron_pickaxe",
                "minecraft:golden_pickaxe", "minecraft:diamond_pickaxe", "minecraft:netherite_pickaxe",
            )
            missing_stone = max(0, 8 * batches - total("cobblestone"))
            needs_wooden_pickaxe = missing_stone > 0 and not any(total(item_id) > 0 for item_id in pickaxe_ids)
            stick_batches = 1 if needs_wooden_pickaxe and total("stick") < 2 else 0
            required_planks = ensure_crafting_table(stick_batches * 2 + (3 if needs_wooden_pickaxe else 0))
            prepare_planks(required_planks)
            if stick_batches:
                steps.append(skill("craft", "minecraft:stick", stick_batches, 8))
            append_crafting_table()
            if needs_wooden_pickaxe:
                steps.append(skill("craft", "minecraft:wooden_pickaxe", 1, 8))
            if missing_stone > 0:
                steps.append(skill("collect_blocks", "minecraft:stone", missing_stone, 28))
            steps.append(skill("craft", target, batches, 8))
            return steps

        tool_requirements = {
            "minecraft:wooden_pickaxe": ("planks", 3, False),
            "minecraft:wooden_sword": ("planks", 2, False),
            "minecraft:stone_pickaxe": ("cobblestone", 3, False),
            "minecraft:stone_sword": ("cobblestone", 2, False),
            "minecraft:iron_pickaxe": ("iron_ingot", 3, True),
            "minecraft:iron_sword": ("iron_ingot", 2, True),
        }
        requirement = tool_requirements.get(target)
        if requirement is None:
            required_planks = ensure_crafting_table()
            prepare_planks(required_planks)
            append_crafting_table()
            steps.append(skill("craft", target, batches, 8))
            return steps

        material, per_batch, needs_smelt = requirement
        material_needed = per_batch * batches
        missing_material = max(0, material_needed - total(material))
        raw_available = total("raw_iron") if "iron" in material else total("raw_gold")
        raw_shortage = max(0, missing_material - raw_available) if needs_smelt else 0
        pickaxe_tiers = (
            "minecraft:wooden_pickaxe", "minecraft:stone_pickaxe", "minecraft:iron_pickaxe",
            "minecraft:golden_pickaxe", "minecraft:diamond_pickaxe", "minecraft:netherite_pickaxe",
        )
        stone_pickaxe_tiers = pickaxe_tiers[1:]
        has_any_pickaxe = any(total(item_id) > 0 for item_id in pickaxe_tiers)
        has_stone_pickaxe = any(total(item_id) > 0 for item_id in stone_pickaxe_tiers)
        needs_stone_pickaxe = raw_shortage > 0 and not has_stone_pickaxe
        needs_new_furnace = needs_smelt and missing_material > 0 and not furnaces and total("furnace") <= 0

        stone_required = 0
        if material == "cobblestone":
            stone_required += missing_material
        if needs_stone_pickaxe:
            stone_required += 3
        if needs_new_furnace:
            stone_required += 8
        missing_stone = max(0, stone_required - total("cobblestone"))
        needs_wooden_pickaxe = missing_stone > 0 and not has_any_pickaxe

        sticks_needed = (2 if "pickaxe" in target else 1) * batches
        if needs_wooden_pickaxe:
            sticks_needed += 2
        if needs_stone_pickaxe:
            sticks_needed += 2
        missing_sticks = max(0, sticks_needed - total("stick"))
        stick_batches = (missing_sticks + 3) // 4
        required_planks = stick_batches * 2
        if material == "planks":
            required_planks += material_needed
        if needs_wooden_pickaxe:
            required_planks += 3
        required_planks = ensure_crafting_table(required_planks)
        prepare_planks(required_planks)
        if missing_sticks > 0:
            steps.append(skill("craft", "minecraft:stick", stick_batches, 8))
        append_crafting_table()

        if needs_wooden_pickaxe:
            steps.append(skill("craft", "minecraft:wooden_pickaxe", 1, 8))
        if missing_stone > 0:
            steps.append(skill("collect_blocks", "minecraft:stone", missing_stone, 28))
        if needs_stone_pickaxe:
            steps.append(skill("craft", "minecraft:stone_pickaxe", 1, 8))

        if needs_smelt and missing_material > 0:
            if raw_shortage > 0:
                steps.append(skill("collect_blocks", "iron_ore", raw_shortage, 28))
            if total("coal") + total("charcoal") <= 0:
                steps.append(skill("collect_blocks", "coal_ore", 1, 24))
            if not furnaces:
                if needs_new_furnace:
                    steps.append(skill("craft", "minecraft:furnace", 1, 8))
                steps.append(skill("place", "minecraft:furnace", 1, 8))
            steps.append(skill("smelt", "iron", missing_material, 24))

        steps.append(skill("craft", target, batches, 8))
        return steps

    @staticmethod
    def _is_resumable(task: dict[str, Any]) -> bool:
        return bool(task.get("id")) and str(task.get("kind", "")) in {
            "collect_blocks", "collect_drops", "explore", "travel", "follow", "guard",
            "craft", "smelt", "place", "build", "farm", "store",
        }

    @staticmethod
    def _contains(text: str, options: tuple[str, ...]) -> bool:
        lowered = text.lower()
        return any(option in lowered for option in options)

    @staticmethod
    def describe_skill(args: dict[str, Any]) -> str:
        kind = args.get("kind")
        target = args.get("target", "*")
        count = args.get("count", 1)
        if kind == "collect_blocks":
            return f"连续收集 {count} 个 {target}"
        if kind == "collect_drops":
            return f"捡取附近的 {target}"
        if kind == "follow":
            return "持续跟随玩家"
        if kind == "travel":
            return f"前往记住的地点 {target}"
        if kind == "guard":
            return "在附近守卫玩家"
        if kind == "craft":
            return f"制作 {count} 批 {target}"
        if kind == "smelt":
            return f"熔炼 {count} 个 {target}"
        if kind == "place":
            return f"在附近放置 {target}"
        if kind == "build":
            return f"建造 {target} 蓝图"
        if kind == "farm":
            return f"连续照料 {count} 处成熟作物"
        if kind == "store":
            return f"把 {target} 分类存入附近容器"
        return "自主探索附近区域"

    @staticmethod
    def plan_for(args: dict[str, Any]) -> list[str]:
        kind = args.get("kind")
        if kind == "collect_blocks":
            return ["搜索目标方块", "寻路接近", "连续采集并捡起掉落物", "验证数量", "报告结果"]
        if kind == "collect_drops":
            return ["扫描附近掉落物", "逐个接近并拾取", "验证背包变化", "报告结果"]
        if kind == "follow":
            return ["保持合适距离", "绕开障碍", "等待新的指示"]
        if kind == "travel":
            return ["读取记住的目标坐标", "持续寻路并绕开障碍", "确认抵达目标附近", "报告沿途结果"]
        if kind == "guard":
            return ["观察威胁", "拦截敌对生物", "确认玩家安全"]
        if kind == "craft":
            return ["检查配方和材料", "执行服务器真实配方", "验证产物", "报告缺少的前置材料"]
        if kind == "smelt":
            return ["寻找并接近熔炉", "装入匹配原料和燃料", "等待熔炼", "收取并验证产物"]
        if kind == "place":
            return ["确认背包中有目标设施", "寻找安全且可到达的空位", "真实放置方块", "验证设施出现在世界中"]
        if kind == "build":
            return ["检查建材和安全空位", "选择蓝图锚点", "执行建造", "验证实际放置数量"]
        if kind == "farm":
            return ["寻找成熟作物", "逐块收割并补种", "收集产物", "确认农田状态"]
        if kind == "store":
            return ["寻找附近容器", "接近容器", "按目标转移物资", "确认背包和容器变化"]
        return ["选择探索方向", "持续移动并观察", "记录新区域", "安全返回"]

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()
