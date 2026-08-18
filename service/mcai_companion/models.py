from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class Action:
    type: str
    args: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class Decision:
    reply: str
    actions: list[Action] = field(default_factory=list)
    mood: str = "平静"
    thought: str = ""
    goal: str = ""
    plan: list[str] = field(default_factory=list)
    task_status: str = "continue"
    relationship_delta: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reply": self.reply,
            "actions": [action.to_dict() for action in self.actions],
            "mood": self.mood,
            "thought": self.thought,
            "goal": self.goal,
            "plan": self.plan,
            "task_status": self.task_status,
            "relationship_delta": self.relationship_delta,
        }


@dataclass(slots=True)
class GameContext:
    companion_id: str = "lumi"
    player_name: str = "玩家"
    message: str = ""
    event_type: str = "chat"
    world: dict[str, Any] = field(default_factory=dict)
    request_id: str = ""

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "GameContext":
        return cls(
            companion_id=str(payload.get("companion_id") or "lumi")[:64],
            player_name=str(payload.get("player_name") or "玩家")[:64],
            message=str(payload.get("message") or "")[:8000],
            event_type=str(payload.get("event_type") or "chat")[:64],
            world=payload.get("world") if isinstance(payload.get("world"), dict) else {},
            request_id=str(payload.get("request_id") or "")[:128],
        )
