from __future__ import annotations

import json

from .models import Action, Decision
from .tools import ToolRegistry


class ActionPolicy:
    def __init__(self, registry: ToolRegistry, allowed: frozenset[str], max_actions: int):
        self._registry = registry
        self._allowed = allowed
        self._max_actions = max(0, max_actions)

    def sanitize(self, decision: Decision) -> tuple[Decision, list[str]]:
        accepted: list[Action] = []
        seen: set[tuple[str, str]] = set()
        warnings: list[str] = []
        for action in decision.actions[: self._max_actions]:
            if action.type not in self._allowed:
                warnings.append(f"动作 {action.type} 未在白名单中")
                continue
            spec = self._registry.get(action.type)
            if spec is None:
                warnings.append(f"动作 {action.type} 没有已注册的执行规范")
                continue
            valid, reason = spec.validator(action.args)
            if not valid:
                warnings.append(f"动作 {action.type} 参数无效：{reason}")
                continue
            fingerprint = (action.type, json.dumps(action.args, ensure_ascii=False, sort_keys=True))
            if fingerprint in seen:
                warnings.append(f"动作 {action.type} 与本轮已有动作重复，已去除")
                continue
            seen.add(fingerprint)
            accepted.append(action)
        if len(decision.actions) > self._max_actions:
            warnings.append("动作数量超过单轮上限，已截断")
        clean = Decision(
            reply=decision.reply.strip()[:600],
            actions=accepted,
            mood=decision.mood.strip()[:40] or "平静",
            thought=decision.thought.strip()[:300],
            goal=decision.goal.strip()[:200],
            plan=[str(step).strip()[:200] for step in decision.plan[:24] if str(step).strip()],
            task_status=decision.task_status if decision.task_status in {"continue", "complete"} else "continue",
            relationship_delta={
                key: max(-0.05, min(0.05, float(value)))
                for key, value in decision.relationship_delta.items()
                if key in {"trust", "affection", "respect"} and isinstance(value, (int, float))
            },
        )
        return clean, warnings
