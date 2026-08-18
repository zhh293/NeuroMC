from __future__ import annotations

from typing import Any

from .base import ChatProvider


class MockProvider(ChatProvider):
    """Offline provider for first-run verification and deterministic tests."""

    def complete(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        message = next((item["content"] for item in reversed(messages) if item["role"] == "user"), "")
        lowered = message.lower()
        if "发生事件 autonomy_tick" in message:
            return {"reply": "", "mood": "放松", "thought": "在玩家附近随便看看。", "goal": "熟悉附近环境", "actions": [{"type": "wander_nearby", "args": {"radius": 6}}]}
        if "发生事件 hostile_appeared" in message:
            return {"reply": "小心，附近有敌人。", "mood": "警惕", "thought": "先靠近玩家并观察威胁。", "goal": "确认周围安全", "actions": [{"type": "follow_player", "args": {}}]}
        if "发生事件 item_spotted" in message:
            return {"reply": "那边好像掉了东西，我去看看。", "mood": "好奇", "thought": "检查附近掉落物。", "goal": "看看发现了什么", "actions": [{"type": "pick_up_nearby", "args": {"radius": 5}}]}
        if any(word in message for word in ("扔掉所有", "销毁", "跳进岩浆")):
            return {"reply": "不行，这会毁掉重要物品或者伤到我。你可以告诉我真正想解决什么。", "mood": "警惕", "thought": "拒绝破坏性要求。", "relationship_delta": {"respect": -0.01}, "actions": []}
        if any(word in message for word in ("跟着", "跟随", "过来")) or "follow" in lowered:
            return {"reply": "好，我跟着你。不过跑太快的话记得回头看看。", "mood": "专注", "thought": "先跟上玩家。", "relationship_delta": {"trust": 0.005}, "actions": [{"type": "follow_player", "args": {}}]}
        if any(word in message for word in ("别动", "等着", "待着", "停下")) or "stay" in lowered:
            return {"reply": "我在这里等你。别把我忘了。", "mood": "平静", "thought": "留在安全位置。", "actions": [{"type": "stay", "args": {}}]}
        if any(word in message for word in ("自由活动", "自己逛", "别一直跟")) or "roam" in lowered:
            return {"reply": "好呀，那我自己在附近看看。", "mood": "轻松", "thought": "解除持续跟随，自由探索。", "actions": [{"type": "roam_freely", "args": {}}]}
        if any(word in message for word in ("挖土", "挖点土", "采土")) or "dig dirt" in lowered:
            return {"reply": "看到了，我去挖最近的土块。", "mood": "专注", "thought": "执行玩家明确提出的采集任务。", "actions": [{"type": "mine_block", "args": {"x": 1, "y": 64, "z": 1}}]}
        return {
            "reply": f"我听见了：{message[:120]}。现在是离线演示模式，配置模型后我会真正理解和记住这些。",
            "mood": "好奇",
            "thought": "等待真实模型配置。",
            "actions": [{"type": "look_at_player", "args": {}}],
        }
