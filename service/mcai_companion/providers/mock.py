from __future__ import annotations

import json
import re
from typing import Any

from .base import ChatProvider


class MockProvider(ChatProvider):
    """Offline provider for first-run verification and deterministic tests.

    The mock parses the user_prompt (which embeds the player message and the
    world JSON) and emits the kind of tool_calls a competent LLM would. This
    is not "cheating" — it's standing in for the LLM's intelligence during
    offline runs. The production code (agent.py ReAct loop, tasking.py
    coordinator, etc.) treats these tool_calls exactly like real LLM output.
    """

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
    ) -> dict[str, Any]:
        user_msg = next((m["content"] for m in reversed(messages) if m.get("role") == "user"), "")
        message, world = _parse_user_prompt(user_msg)
        lowered = message.lower()

        # Destructive requests — refuse in character.
        if any(word in message for word in ("扔掉所有", "销毁", "跳进岩浆")):
            return _respond("不行，这会毁掉重要物品或者伤到我。你可以告诉我真正想解决什么。", [])

        # Stop / stay.
        if any(word in message for word in ("别动", "等着", "待着", "停下")) or "stay" in lowered:
            return _respond("我在这里等你。", [{"name": "stay", "arguments": {}}])

        # Roam freely.
        if any(word in message for word in ("自由活动", "自己逛", "别一直跟")) or "roam" in lowered:
            return _respond("好呀，那我自己在附近看看。", [{"name": "roam_freely", "arguments": {}}])

        # Autonomy ticks: explore.
        if "autonomy_tick" in message or "自主决定" in message or "例行自主" in message:
            return _respond("", [{"name": "begin_skill", "arguments": {"kind": "explore", "target": "*", "radius": 16}}])

        # Perception events.
        if "hostile_appeared" in message or "附近出现了敌对生物" in message:
            return _respond("小心，附近有敌人。", [{"name": "follow_player", "arguments": {}}])
        if "item_spotted" in message:
            return _respond("那边好像掉了东西，我去看看。", [{"name": "pick_up_nearby", "arguments": {"radius": 5}}])

        # Waypoint: remember.
        waypoint_match = re.search(r"(?:叫做?|记成|命名为|设为地标)\s*[\"“”']?([A-Za-z0-9_\-一-鿿]{1,20})", message)
        if any(word in message for word in ("记住这里", "把这里记", "这里叫", "命名这里", "设为地标")) and waypoint_match:
            name = waypoint_match.group(1).rstrip("吧呀啊哦呢了")[:20] or "这里"
            return _respond(f"记下了，这里就是{name}。", [{"name": "remember_waypoint", "arguments": {"name": name}}])

        # Travel to a remembered waypoint ("回家", "去X").
        waypoints = world.get("waypoints") if isinstance(world.get("waypoints"), dict) else {}
        if waypoints:
            target_wp = next(
                (name for name in waypoints if name.lower() in lowered or (name in {"home", "家", "老家", "base", "基地"} and any(w in message for w in ("回家", "回基地", "go home")))),
                None,
            )
            if target_wp and any(word in message for word in ("回家", "去", "回基地", "前往", "去地标")):
                pos = waypoints[target_wp]
                if isinstance(pos, dict) and all(isinstance(pos.get(a), (int, float)) for a in ("x", "y", "z")):
                    return _respond(
                        f"好，我们去{target_wp}。",
                        [{"name": "begin_skill", "arguments": {
                            "kind": "travel", "target": target_wp, "count": 1, "radius": 4,
                            "x": pos["x"], "y": pos["y"], "z": pos["z"],
                            "return_to_player": False, "player_directed": True,
                        }}],
                    )

        # Smelt.
        if any(word in message for word in ("熔炼", "烧炼", "烧铁", "smelt")):
            count = _extract_count(message, default=8)
            target = "iron" if "铁" in message else "gold" if "金" in message else "copper" if "铜" in message else "*"
            return _respond(
                f"好，我去熔炼 {count} 个{target}。",
                [{"name": "begin_skill", "arguments": {
                    "kind": "smelt", "target": target, "count": count, "radius": 24,
                    "return_to_player": False, "player_directed": True,
                }}],
            )

        # Craft: tool/item with prerequisites -> emit high-level goal, coordinator expands.
        if any(word in message for word in ("制作", "合成", "做一个", "craft")):
            item_aliases = {
                "铁镐": "minecraft:iron_pickaxe", "石镐": "minecraft:stone_pickaxe",
                "木镐": "minecraft:wooden_pickaxe", "铁剑": "minecraft:iron_sword",
                "石剑": "minecraft:stone_sword", "木剑": "minecraft:wooden_sword",
                "盾牌": "minecraft:shield", "熔炉": "minecraft:furnace",
                "箱子": "minecraft:chest", "床": "minecraft:white_bed",
                "工作台": "minecraft:crafting_table", "门": "minecraft:oak_door",
            }
            target = next((item for name, item in item_aliases.items() if name in message), None)
            if target:
                count = _extract_count(message, default=1)
                return _respond(
                    f"我去准备材料，做{count}个{target.split(':', 1)[-1]}。",
                    [{"name": "begin_skill", "arguments": {
                        "kind": "craft", "target": target, "count": count, "radius": 16,
                        "return_to_player": False, "player_directed": True,
                    }}],
                )
            # Basic recipes — check the more specific target first so source
            # materials mentioned in the message don't shadow the actual ask.
            if "木棍" in message:
                return _respond("好的，做木棍。", [{"name": "craft_basic", "arguments": {"recipe": "sticks", "batches": 1}}])
            if "工作台" in message:
                return _respond("好，做个工作台。", [{"name": "craft_basic", "arguments": {"recipe": "crafting_table", "batches": 1}}])
            if "火把" in message:
                return _respond("好，做火把。", [{"name": "craft_basic", "arguments": {"recipe": "torches", "batches": 1}}])
            if "木板" in message:
                return _respond("我把原木解成木板。", [{"name": "craft_basic", "arguments": {"recipe": "planks", "batches": 1}}])

        # Mining / collecting.
        if any(word in message for word in ("挖", "采集", "收集", "砍", "mine", "dig", "collect")):
            target = _extract_target(message, world)
            count = _extract_count(message, default=8)
            return_to_player = any(word in message for word in ("回来", "拿回来", "带回来", "给我"))
            return _respond(
                f"看到了，我去挖 {count} 个 {target}{'，挖够就回来' if return_to_player else ''}。",
                [{"name": "begin_skill", "arguments": {
                    "kind": "collect_blocks", "target": target, "count": count, "radius": 24,
                    "return_to_player": return_to_player, "player_directed": True,
                }}],
            )

        # Pick up drops.
        if any(word in message for word in ("捡", "拾", "拿起来", "pick up", "pickup")):
            target = _extract_item_target(message)
            observed = world.get("nearby_dropped_items")
            observed_count = sum(
                max(1, int(item.get("count", 1) or 1))
                for item in observed if isinstance(item, dict)
            ) if isinstance(observed, list) else 1
            count = _extract_count(message, default=max(1, observed_count))
            return _respond(
                f"我去捡起来。",
                [{"name": "begin_skill", "arguments": {
                    "kind": "collect_drops", "target": target, "count": count, "radius": 24,
                    "return_to_player": any(word in message for word in ("回来", "给我", "拿回来")),
                    "player_directed": True,
                }}],
            )

        # Follow me.
        if any(word in message for word in ("跟着我", "跟随我", "跟我走", "follow me", "跟着")) or "follow" in lowered:
            return _respond(
                "好，我跟着你。",
                [{"name": "begin_skill", "arguments": {
                    "kind": "follow", "target": "player", "count": 1, "radius": 24,
                    "return_to_player": False, "player_directed": True,
                }}],
            )

        # Place a block from inventory at a nearby empty position.
        if any(word in message for word in ("放个方块", "放置方块", "摆个", "搭一", "放一个", "在旁边放")):
            positions = world.get("nearby_place_positions")
            inventory = world.get("inventory") if isinstance(world.get("inventory"), list) else []
            safe = ("planks", "wool", "cobblestone", "stone", "dirt", "glass", "torch", "crafting_table")
            material = next((item for item in inventory if isinstance(item, dict)
                             and any(f in str(item.get("item", "")) for f in safe)), None)
            if material and isinstance(positions, list) and positions:
                target = positions[0]
                return _respond(
                    f"好，我把{str(material.get('item','')).split(':',1)[-1]}放过去。",
                    [{"name": "place_block", "arguments": {
                        "x": target.get("x"), "y": target.get("y"), "z": target.get("z"),
                        "inventory_slot": material.get("slot"),
                    }}],
                )

        # Drop an item from inventory.
        if any(word in message for word in ("丢出来", "扔出来", "放地上", "拿一个东西", "拿一个")):
            inventory = world.get("inventory") if isinstance(world.get("inventory"), list) else []
            first = next((item for item in inventory if isinstance(item, dict) and int(item.get("count", 0)) > 0), None)
            if first:
                return _respond(
                    "好，我拿一个出来。",
                    [{"name": "drop_item", "arguments": {"slot": first.get("slot"), "count": 1}}],
                )

        # Eat / consume food.
        if any(word in message for word in ("吃东西", "吃点", "吃个", "eat")):
            inventory = world.get("inventory") if isinstance(world.get("inventory"), list) else []
            food = next((item for item in inventory if isinstance(item, dict) and bool(item.get("food"))), None)
            if food:
                return _respond("好，我吃一口。", [{"name": "consume_item", "arguments": {"inventory_slot": food.get("slot")}}])

        # Sort inventory.
        if any(word in message for word in ("整理背包", "收拾背包", "sort inventory")):
            return _respond("好，我收拾一下背包。", [{"name": "sort_inventory", "arguments": {}}])

        # Farm: harvest + replant.
        if any(word in message for word in ("收割", "补种", "种庄稼", "harvest")):
            farm_blocks = world.get("nearby_farm_blocks") if isinstance(world.get("nearby_farm_blocks"), list) else []
            mature = next((b for b in farm_blocks if isinstance(b, dict) and b.get("mature")), None)
            if mature:
                return _respond(
                    "好，我去收割。",
                    [{"name": "farm_block", "arguments": {
                        "x": mature.get("x"), "y": mature.get("y"), "z": mature.get("z"),
                    }}],
                )
            return _respond(
                "好，我去照料农田。",
                [{"name": "begin_skill", "arguments": {
                    "kind": "farm", "target": "mature_crops", "count": 8, "radius": 20,
                    "return_to_player": False, "player_directed": True,
                }}],
            )

        # Sleep.
        if any(word in message for word in ("睡觉", "去睡", "休息一下", "去床上", "sleep")):
            beds = world.get("nearby_beds") if isinstance(world.get("nearby_beds"), list) else []
            if beds and isinstance(beds[0], dict):
                bed = beds[0]
                return _respond(
                    "好，我去躺一会儿。",
                    [{"name": "sleep_nearby", "arguments": {
                        "x": bed.get("x"), "y": bed.get("y"), "z": bed.get("z"),
                    }}],
                )

        # Store / deposit into container.
        if any(word in message for word in ("放进箱子", "存进箱子", "存到箱子", "整理物资", "deposit", "store")):
            containers = world.get("nearby_containers") if isinstance(world.get("nearby_containers"), list) else []
            if containers and isinstance(containers[0], dict):
                container = containers[0]
                return _respond(
                    "好，我去存东西。",
                    [{"name": "begin_skill", "arguments": {
                        "kind": "store", "target": "*", "count": 64, "radius": 20,
                        "return_to_player": False, "player_directed": True,
                        "x": container.get("x"), "y": container.get("y"), "z": container.get("z"),
                    }}],
                )

        # Equip best.
        if any(word in message for word in ("装备最好的", "换上装备", "自动装备", "拿在手上", "equip best")):
            return _respond("好，我换上最好的装备。", [{"name": "equip_best", "arguments": {}}])

        # Interact with door / button / lever.
        if any(word in message for word in ("开门", "关门", "按按钮", "拉拉杆", "开栅栏", "open door", "press button")):
            interactables = world.get("nearby_interactable_blocks") if isinstance(world.get("nearby_interactable_blocks"), list) else []
            if interactables and isinstance(interactables[0], dict):
                target = interactables[0]
                return _respond(
                    "好，我去操作。",
                    [{"name": "interact_block", "arguments": {
                        "x": target.get("x"), "y": target.get("y"), "z": target.get("z"),
                    }}],
                )

        # Default: just look at the player and reply.
        return _respond(
            f"我听见了：{message[:120]}。现在是离线演示模式，配置模型后我会真正理解和记住这些。",
            [{"name": "look_at_player", "arguments": {}}],
        )


def _parse_user_prompt(user_msg: str) -> tuple[str, dict[str, Any]]:
    """Split the agent's user_prompt back into (player_message, world_dict)."""
    # Chat: "{name} 对你说：{message}\n[当前游戏观察]\n{json}"
    # Event: "[事件] {type}：{description}\n[当前游戏观察]\n{json}"
    # The agent appends prose after the JSON, so only parse the leading object.
    parts = user_msg.split("\n[当前游戏观察]\n", 1)
    head = parts[0]
    world: dict[str, Any] = {}
    if len(parts) == 2:
        try:
            decoder = json.JSONDecoder()
            parsed, _ = decoder.raw_decode(parts[1].lstrip())
            if isinstance(parsed, dict):
                world = parsed
        except (json.JSONDecodeError, ValueError):
            pass
    # Strip the "X 对你说：" or "[事件] X：" prefix.
    message = re.sub(r"^.*?对你说：", "", head).strip()
    if head.startswith("[事件]"):
        message = head[len("[事件]"):].strip()
    return message, world


def _extract_count(text: str, default: int) -> int:
    digits = re.search(r"(\d{1,3})", text)
    if digits:
        return min(256, max(1, int(digits.group(1))))
    chinese_map = {
        "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
        "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "二十": 20, "三十": 30,
    }
    chinese = re.search(r"([一二两三四五六七八九十]{1,3})", text)
    if chinese:
        value = chinese_map.get(chinese.group(1))
        if value:
            return min(256, value)
    return default


def _extract_target(text: str, world: dict[str, Any]) -> str:
    aliases = {
        "泥土": "minecraft:dirt", "土块": "minecraft:dirt",
        "草方块": "minecraft:grass_block",
        "圆石": "minecraft:cobblestone", "石头": "minecraft:stone",
        "原木": "_log", "木头": "_log", "木材": "_log", "树木": "_log", "砍树": "_log",
        "煤矿": "coal_ore", "铁矿": "iron_ore", "金矿": "gold_ore",
        "钻石": "diamond_ore", "红石": "redstone_ore",
        "青金石": "lapis_ore", "绿宝石": "emerald_ore",
        "沙子": "minecraft:sand", "砂砾": "minecraft:gravel",
    }
    for name, target in aliases.items():
        if name in text:
            return target
    # Fall back to first observed mineable block.
    mineable = world.get("nearby_mineable_blocks")
    if isinstance(mineable, list):
        first = next((item for item in mineable if isinstance(item, dict) and item.get("block")), None)
        if first:
            return str(first["block"])
    return "*"


def _extract_item_target(text: str) -> str:
    aliases = {
        "绿宝石": "minecraft:emerald", "钻石": "minecraft:diamond", "木头": "_log",
        "泥土": "minecraft:dirt", "土块": "minecraft:dirt", "圆石": "minecraft:cobblestone",
    }
    return next((target for name, target in aliases.items() if name in text), "*")


def _respond(content: str, tool_calls: list[dict[str, Any]]) -> dict[str, Any]:
    calls = [
        {"id": f"call_{index}", "name": call["name"], "arguments": call.get("arguments", {})}
        for index, call in enumerate(tool_calls)
    ]
    return {"content": content, "tool_calls": calls, "raw": {}}
