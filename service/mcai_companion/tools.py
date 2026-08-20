from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


Validator = Callable[[dict[str, Any]], tuple[bool, str]]


# Reusable JSON schema fragments ------------------------------------------------
_NUMBER = {"type": "number"}
_INTEGER = {"type": "integer"}
_STRING = {"type": "string"}
_OPTIONAL_RADIUS = {"type": "number", "minimum": 1, "maximum": 16, "default": 6}
_PICKUP_RADIUS = {"type": "number", "minimum": 1, "maximum": 8, "default": 4}
_COMBAT_RADIUS = {"type": "number", "minimum": 2, "maximum": 12, "default": 8}
_EQUIPMENT_SLOT = {"type": "string", "enum": ["mainhand", "offhand", "head", "chest", "legs", "feet"]}
_COORDS = {
    "x": _NUMBER,
    "y": _NUMBER,
    "z": _NUMBER,
}


def _coords(required: bool = True) -> dict[str, Any]:
    schema = {"type": "object", "properties": dict(_COORDS)}
    if required:
        schema["required"] = ["x", "y", "z"]
    return schema


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool exposed to the LLM via native function-calling.

    ``parameters`` is a JSON Schema dict in the shape OpenAI/DeepSeek expect
    for the ``tools`` field. ``validator`` is an optional runtime check that
    runs *after* schema validation and may consult the live world snapshot
    (e.g. "target slot must not be empty") — it returns ``(ok, reason)``.
    """

    name: str
    description: str
    parameters: dict[str, Any]
    validator: Validator
    # Schema fragments are shared by reference; mutators are forbidden. Keep
    # this sentinel so dataclass(eq=True) stays cheap without deep-copying.
    _frozen: bool = field(default=True, repr=False, compare=False)

    def prompt_line(self) -> str:
        props = self.parameters.get("properties", {})
        required = set(self.parameters.get("required", []))
        if not props:
            return f"- {self.name}()：{self.description}"
        parts: list[str] = []
        for name, spec in props.items():
            kind = _render_type(spec)
            optional = "" if name in required else "?"
            parts.append(f"{name}{optional}:{kind}")
        return f"- {self.name}({', '.join(parts)})：{self.description}"


def _render_type(spec: dict[str, Any]) -> str:
    if "enum" in spec:
        return "|".join(str(v) for v in spec["enum"])
    kind = spec.get("type", "?")
    constraints = ""
    if "minimum" in spec and "maximum" in spec:
        constraints = f"[{spec['minimum']}..{spec['maximum']}]"
    if kind == "array":
        items = spec.get("items", {})
        inner = _render_type(items) if isinstance(items, dict) else "?"
        return f"array<{inner}>"
    return f"{kind}{constraints}"


# Validators --------------------------------------------------------------------
def _always(_: dict[str, Any]) -> tuple[bool, str]:
    return True, ""


def _text(args: dict[str, Any]) -> tuple[bool, str]:
    value = args.get("text")
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        return False, "text 必须是 1 到 300 字符的文本"
    return True, ""


def _move(args: dict[str, Any]) -> tuple[bool, str]:
    for key in ("x", "y", "z"):
        if not isinstance(args.get(key), (int, float)):
            return False, f"{key} 必须是数字"
        if abs(float(args[key])) > 30_000_000:
            return False, f"{key} 超出世界边界"
    return True, ""


def _slot(args: dict[str, Any]) -> tuple[bool, str]:
    if args.get("slot") not in {"mainhand", "offhand", "head", "chest", "legs", "feet"}:
        return False, "slot 必须是 mainhand/offhand/head/chest/legs/feet"
    return True, ""


def _equip(args: dict[str, Any]) -> tuple[bool, str]:
    valid, reason = _slot(args)
    if not valid:
        return valid, reason
    inventory_slot = args.get("inventory_slot")
    if not isinstance(inventory_slot, int) or not 0 <= inventory_slot < 18:
        return False, "inventory_slot 必须是 0 到 17 的整数"
    return True, ""


def _drop(args: dict[str, Any]) -> tuple[bool, str]:
    slot = args.get("slot")
    count = args.get("count", 1)
    if not isinstance(slot, int) or not 0 <= slot < 18:
        return False, "slot 必须是 0 到 17 的整数"
    if not isinstance(count, int) or not 1 <= count <= 64:
        return False, "count 必须是 1 到 64 的整数"
    return True, ""


def _pickup_radius(args: dict[str, Any]) -> tuple[bool, str]:
    radius = args.get("radius", 4)
    if not isinstance(radius, (int, float)) or not 1 <= float(radius) <= 8:
        return False, "radius 必须是 1 到 8 之间的数字"
    return True, ""


def _combat_radius(args: dict[str, Any]) -> tuple[bool, str]:
    radius = args.get("radius", 8)
    if not isinstance(radius, (int, float)) or not 2 <= float(radius) <= 12:
        return False, "radius 必须是 2 到 12 之间的数字"
    return True, ""


def _radius(args: dict[str, Any]) -> tuple[bool, str]:
    radius = args.get("radius", 6)
    if not isinstance(radius, (int, float)) or not 1 <= float(radius) <= 16:
        return False, "radius 必须是 1 到 16 之间的数字"
    return True, ""


def _place(args: dict[str, Any]) -> tuple[bool, str]:
    valid, reason = _move(args)
    if not valid:
        return valid, reason
    inventory_slot = args.get("inventory_slot")
    if not isinstance(inventory_slot, int) or not 0 <= inventory_slot < 18:
        return False, "inventory_slot 必须是 0 到 17 的整数"
    return True, ""


def _craft(args: dict[str, Any]) -> tuple[bool, str]:
    if args.get("recipe") not in {"planks", "sticks", "crafting_table", "torches"}:
        return False, "recipe 必须是 planks/sticks/crafting_table/torches"
    batches = args.get("batches", 1)
    if not isinstance(batches, int) or not 1 <= batches <= 4:
        return False, "batches 必须是 1 到 4 的整数批次数"
    return True, ""


def _resource_id(value: Any) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= 128:
        return False
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789_-.:/")
    return all(char in allowed for char in value.lower())


def _container(args: dict[str, Any]) -> tuple[bool, str]:
    valid, reason = _move(args)
    if not valid:
        return valid, reason
    if args.get("mode") not in {"deposit", "withdraw"}:
        return False, "mode 必须是 deposit 或 withdraw"
    slot = args.get("slot")
    count = args.get("count", 1)
    if not isinstance(slot, int) or not 0 <= slot < 54:
        return False, "slot 必须是 0 到 53 的整数"
    if not isinstance(count, int) or not 1 <= count <= 64:
        return False, "count 必须是 1 到 64 的整数"
    return True, ""


def _furnace(args: dict[str, Any]) -> tuple[bool, str]:
    valid, reason = _move(args)
    if not valid:
        return valid, reason
    if args.get("mode") not in {"load_input", "load_fuel", "collect_output"}:
        return False, "mode 必须是 load_input/load_fuel/collect_output"
    slot = args.get("inventory_slot", 0)
    if not isinstance(slot, int) or not 0 <= slot < 18:
        return False, "inventory_slot 必须是 0 到 17 的整数"
    return True, ""


def _inventory_slot(args: dict[str, Any]) -> tuple[bool, str]:
    slot = args.get("inventory_slot")
    if not isinstance(slot, int) or not 0 <= slot < 18:
        return False, "inventory_slot 必须是 0 到 17 的整数"
    return True, ""


def _craft_item(args: dict[str, Any]) -> tuple[bool, str]:
    if not _resource_id(args.get("item")):
        return False, "item 必须是合法的物品或配方资源 ID"
    batches = args.get("batches", 1)
    if not isinstance(batches, int) or not 1 <= batches <= 8:
        return False, "batches 必须是 1 到 8"
    return True, ""


def _blueprint(args: dict[str, Any]) -> tuple[bool, str]:
    valid, reason = _move(args)
    if not valid:
        return valid, reason
    if args.get("blueprint") not in {"marker", "wall", "floor", "shelter"}:
        return False, "blueprint 必须是 marker/wall/floor/shelter"
    slot = args.get("material_slot")
    size = args.get("size", 3)
    if not isinstance(slot, int) or not 0 <= slot < 18:
        return False, "material_slot 必须是 0 到 17"
    if not isinstance(size, int) or not 1 <= size <= 5:
        return False, "size 必须是 1 到 5"
    return True, ""


def _waypoint(args: dict[str, Any]) -> tuple[bool, str]:
    name = args.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 32:
        return False, "name 必须是 1 到 32 字符"
    if any(key in args for key in ("x", "y", "z")):
        return _move(args)
    return True, ""


def _begin_skill(args: dict[str, Any]) -> tuple[bool, str]:
    kinds = {
        "collect_blocks", "collect_drops", "explore", "travel", "follow",
        "guard", "craft", "smelt", "place", "build", "farm", "store",
    }
    if args.get("kind") not in kinds:
        return False, "kind 必须是 collect_blocks/collect_drops/explore/travel/follow/guard/craft/smelt/place/build/farm/store"
    target = args.get("target", "*")
    if not isinstance(target, str) or not 1 <= len(target) <= 128:
        return False, "target 必须是 1 到 128 字符的方块、物品或目标描述"
    count = args.get("count", 1)
    if not isinstance(count, int) or not 1 <= count <= 256:
        return False, "count 必须是 1 到 256 的整数"
    radius = args.get("radius", 24)
    if not isinstance(radius, (int, float)) or not 2 <= float(radius) <= 48:
        return False, "radius 必须是 2 到 48 之间的数字"
    task_id = args.get("task_id")
    if task_id is not None and (not isinstance(task_id, str) or not 1 <= len(task_id) <= 64):
        return False, "task_id 必须是 1 到 64 字符"
    for key in ("return_to_player", "player_directed"):
        if key in args and not isinstance(args[key], bool):
            return False, f"{key} 必须是布尔值"
    if args.get("kind") == "travel":
        if not all(isinstance(args.get(axis), (int, float)) for axis in ("x", "y", "z")):
            return False, "travel 必须提供数字坐标 x/y/z"
        if abs(float(args["x"])) > 30_000_000 or abs(float(args["z"])) > 30_000_000 \
            or not -128 <= float(args["y"]) <= 512:
            return False, "travel 坐标超出 Minecraft 世界边界"
    return True, ""


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"重复动作：{spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def describe(self, allowed: frozenset[str]) -> str:
        return "\n".join(
            self._tools[name].prompt_line()
            for name in sorted(allowed)
            if name in self._tools
        )

    def public_specs(self, allowed: frozenset[str]) -> list[dict[str, Any]]:
        """Stable introspection shape exposed at ``/v1/actions``."""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            }
            for name, tool in sorted(self._tools.items())
            if name in allowed
        ]

    def public_tool_specs(self, allowed: frozenset[str]) -> list[dict[str, Any]]:
        """OpenAI/DeepSeek ``tools`` array shape for native function-calling."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for name, tool in sorted(self._tools.items())
            if name in allowed
        ]


def _optional(spec: dict[str, Any]) -> dict[str, Any]:
    """Mark a property optional by cloning (schemas are shared singletons)."""
    return {**spec}


def default_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(ToolSpec(
        "say", "在游戏里说一句话",
        {"type": "object", "properties": {"text": {**_STRING, "minLength": 1, "maxLength": 300}}, "required": ["text"]},
        _text,
    ))
    registry.register(ToolSpec("follow_player", "开始持续跟随发出请求的玩家；用于玩家明确要求跟随", {"type": "object", "properties": {"player_directed": {"type": "boolean", "default": True}}}, _always))
    registry.register(ToolSpec("stay", "留在原地并停止跟随", {"type": "object", "properties": {}}, _always))
    registry.register(ToolSpec("roam_freely", "解除持续跟随和坐下状态，按自己的目标自由活动", {"type": "object", "properties": {}}, _always))
    registry.register(ToolSpec("move_to", "移动到指定方块坐标", _coords(), _move))
    registry.register(ToolSpec("look_at_player", "看向发出请求的玩家", {"type": "object", "properties": {}}, _always))
    registry.register(ToolSpec(
        "pick_up_nearby",
        "捡起附近属于伙伴的掉落物",
        {"type": "object", "properties": {"radius": _PICKUP_RADIUS}},
        _pickup_radius,
    ))
    registry.register(ToolSpec(
        "drop_item", "从伙伴背包丢出物品",
        {"type": "object", "properties": {"slot": _INTEGER, "count": _INTEGER}, "required": ["slot"]},
        _drop,
    ))
    registry.register(ToolSpec(
        "equip", "从伙伴背包装备物品到指定装备位",
        {"type": "object", "properties": {"inventory_slot": _INTEGER, "slot": _EQUIPMENT_SLOT}, "required": ["inventory_slot", "slot"]},
        _equip,
    ))
    registry.register(ToolSpec(
        "unequip", "把指定装备位的物品放回伙伴背包",
        {"type": "object", "properties": {"slot": _EQUIPMENT_SLOT}, "required": ["slot"]},
        _slot,
    ))
    registry.register(ToolSpec(
        "wander_nearby", "在当前位置附近自主闲逛",
        {"type": "object", "properties": {"radius": _OPTIONAL_RADIUS}},
        _radius,
    ))
    registry.register(ToolSpec(
        "attack_hostile",
        "攻击附近最近的敌对生物；绝不攻击玩家、中立或友善生物",
        {"type": "object", "properties": {"radius": _COMBAT_RADIUS}},
        _combat_radius,
    ))
    registry.register(ToolSpec(
        "mine_block",
        "挖掘 nearby_mineable_blocks 中的准确坐标；可挖任意普通可破坏方块，包括建筑和容器方块",
        _coords(),
        _move,
    ))
    registry.register(ToolSpec(
        "place_block", "使用伙伴背包指定槽位的方块，在近距离可替换空位放置一块",
        {"type": "object", "properties": {**_COORDS, "inventory_slot": _INTEGER}, "required": ["x", "y", "z", "inventory_slot"]},
        _place,
    ))
    registry.register(ToolSpec(
        "craft_basic",
        "用伙伴背包材料合成基础生存物品；batches 是配方执行批次数，不是产出数量，同一配方单轮只调用一次",
        {"type": "object", "properties": {
            "recipe": {"type": "string", "enum": ["planks", "sticks", "crafting_table", "torches"]},
            "batches": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1},
        }, "required": ["recipe"]},
        _craft,
    ))
    registry.register(ToolSpec("sort_inventory", "合并同类堆叠并按物品 ID 整理伙伴背包", {"type": "object", "properties": {}}, _always))
    registry.register(ToolSpec(
        "transfer_container",
        "在 nearby_containers 指定容器与伙伴背包之间存取物品；deposit 的 slot 是伙伴槽，withdraw 的 slot 是容器槽",
        {"type": "object", "properties": {**_COORDS, "mode": {"type": "string", "enum": ["deposit", "withdraw"]}, "slot": _INTEGER, "count": _INTEGER}, "required": ["x", "y", "z", "mode", "slot", "count"]},
        _container,
    ))
    registry.register(ToolSpec(
        "sort_container", "合并堆叠并按物品 ID 整理观察到的箱子或其他容器",
        _coords(),
        _move,
    ))
    registry.register(ToolSpec(
        "use_furnace", "向观察到的熔炉装入原料/燃料或收取产物",
        {"type": "object", "properties": {**_COORDS, "mode": {"type": "string", "enum": ["load_input", "load_fuel", "collect_output"]}, "inventory_slot": _INTEGER}, "required": ["x", "y", "z", "mode"]},
        _furnace,
    ))
    registry.register(ToolSpec(
        "consume_item", "从伙伴背包吃掉一份食物以恢复生命",
        {"type": "object", "properties": {"inventory_slot": _INTEGER}, "required": ["inventory_slot"]},
        _inventory_slot,
    ))
    registry.register(ToolSpec("equip_best", "根据当前背包自动换上更合适的武器、盾牌和护甲，并显示手持物", {"type": "object", "properties": {}}, _always))
    registry.register(ToolSpec(
        "farm_block", "收割并补种 nearby_farm_blocks 中成熟的作物坐标",
        _coords(),
        _move,
    ))
    registry.register(ToolSpec(
        "interact_block", "操作观察到的门、栅栏门、拉杆或按钮",
        _coords(),
        _move,
    ))
    registry.register(ToolSpec(
        "sleep_nearby", "走到观察到的床边并躺下休息，天亮后自动起身",
        _coords(),
        _move,
    ))
    registry.register(ToolSpec(
        "craft_item",
        "使用服务器当前配方表从伙伴背包合成任意普通工作台配方；item 可为产物或配方 ID",
        {"type": "object", "properties": {"item": _STRING, "batches": {"type": "integer", "minimum": 1, "maximum": 8, "default": 1}}, "required": ["item"]},
        _craft_item,
    ))
    registry.register(ToolSpec(
        "build_blueprint",
        "用自身建材执行受限多方块蓝图；最多 32 方块且必须在近距离安全空位",
        {"type": "object", "properties": {
            "blueprint": {"type": "string", "enum": ["marker", "wall", "floor", "shelter"]},
            **_COORDS, "material_slot": _INTEGER,
            "size": {"type": "integer", "minimum": 1, "maximum": 5, "default": 3},
        }, "required": ["blueprint", "x", "y", "z", "material_slot"]},
        _blueprint,
    ))
    registry.register(ToolSpec(
        "remember_waypoint", "把当前位置或给定坐标记成命名地标",
        {"type": "object", "properties": {"name": {**_STRING, "maxLength": 32}, "x": _NUMBER, "y": _NUMBER, "z": _NUMBER}, "required": ["name"]},
        _waypoint,
    ))
    registry.register(ToolSpec(
        "go_to_waypoint", "前往已经记住的命名地标",
        {"type": "object", "properties": {"name": _STRING}, "required": ["name"]},
        _waypoint,
    ))
    registry.register(ToolSpec(
        "explore_route", "向一个安全的随机方向探索并记住出发位置",
        {"type": "object", "properties": {"radius": _OPTIONAL_RADIUS}},
        _radius,
    ))
    registry.register(ToolSpec(
        "begin_skill",
        "启动可持续执行、会自行寻路和验证完成条件的高层技能；用于采集、拾取、探索、跟随、守卫、合成、熔炼、放置设施、建造、农耕或仓储，不要把多步任务拆成坐标动作",
        {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["collect_blocks", "collect_drops", "explore", "travel", "follow", "guard", "craft", "smelt", "place", "build", "farm", "store"]},
            "target": {"type": "string", "default": "*"},
            "count": {"type": "integer", "minimum": 1, "maximum": 256, "default": 1},
            "radius": {"type": "number", "minimum": 2, "maximum": 48, "default": 24},
            "task_id": {"type": "string"},
            "return_to_player": {"type": "boolean"},
            "player_directed": {"type": "boolean"},
            "x": _NUMBER, "y": _NUMBER, "z": _NUMBER,
        }, "required": ["kind"]},
        _begin_skill,
    ))
    registry.register(ToolSpec("cancel_skill", "取消当前持续技能；用于玩家要求停下、换任务或角色主动放弃受阻任务", {"type": "object", "properties": {}}, _always))
    return registry
