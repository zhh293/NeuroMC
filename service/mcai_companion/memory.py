from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator


@dataclass(frozen=True, slots=True)
class Memory:
    role: str
    content: str
    importance: float
    created_at: str


@dataclass(frozen=True, slots=True)
class Episode:
    event_type: str
    summary: str
    outcome: str
    salience: float
    location: dict[str, Any]
    participants: list[str]
    created_at: str


def _trigrams(text: str) -> set[str]:
    """Character trigrams over a normalized text.

    Works for both Latin and CJK because trigrams span semantic fragments
    ("挖矿" → {"挖矿", "_挖", "矿_"} where _ is a word boundary). Far better
    recall on paraphrase than ``LIKE %word%``.
    """
    if not text:
        return set()
    # Normalize: lowercase, split on whitespace + common punctuation, pad
    # each token with leading/trailing space so bigrams capture word starts.
    normalized = text.lower()
    for char in "，。！？、,.!?;；:\n\t{}[]()\"'\"":
        normalized = normalized.replace(char, " ")
    tokens = [token for token in normalized.split() if token]
    trigrams: set[str] = set()
    for token in tokens:
        padded = f" {token} "
        if len(padded) < 3:
            trigrams.add(padded)
            continue
        for i in range(len(padded) - 2):
            trigrams.add(padded[i : i + 3])
        # Also add the full short tokens (e.g., "go") for exact-match boost.
        if len(token) <= 3:
            trigrams.add(token)
    return trigrams


def _recency_decay(created_at: str, now: datetime) -> float:
    """exp(-Δt / 30 days) so old memories stay accessible but lose weight."""
    try:
        then = datetime.fromisoformat(created_at)
    except (TypeError, ValueError):
        return 0.0
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    delta_seconds = max(0.0, (now - then).total_seconds())
    days = delta_seconds / 86400.0
    import math
    return math.exp(-days / 30.0)


class MemoryStore:
    """Small, durable memory store with no external database dependency."""

    def __init__(self, database: Path):
        database.parent.mkdir(parents=True, exist_ok=True)
        self._database = database
        self._lock = threading.RLock()
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self._database, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    companion_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    importance REAL NOT NULL DEFAULT 0.5,
                    tags TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memories_companion
                    ON memories(companion_id, id DESC);
                CREATE TABLE IF NOT EXISTS episodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    companion_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    outcome TEXT NOT NULL DEFAULT '',
                    salience REAL NOT NULL DEFAULT 0.5,
                    location_json TEXT NOT NULL DEFAULT '{}',
                    participants_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_episodes_companion
                    ON episodes(companion_id, salience DESC, id DESC);
                CREATE TABLE IF NOT EXISTS companion_state (
                    companion_id TEXT PRIMARY KEY,
                    mood TEXT NOT NULL,
                    trust REAL NOT NULL,
                    affection REAL NOT NULL,
                    respect REAL NOT NULL,
                    current_goal TEXT NOT NULL,
                    drives_json TEXT NOT NULL DEFAULT '{}',
                    mind_json TEXT NOT NULL DEFAULT '{}',
                    world_json TEXT NOT NULL DEFAULT '{}',
                    task_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL
                );
                """
            )
            columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(companion_state)").fetchall()
            }
            if "drives_json" not in columns:
                connection.execute(
                    "ALTER TABLE companion_state ADD COLUMN drives_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "task_json" not in columns:
                connection.execute(
                    "ALTER TABLE companion_state ADD COLUMN task_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "mind_json" not in columns:
                connection.execute(
                    "ALTER TABLE companion_state ADD COLUMN mind_json TEXT NOT NULL DEFAULT '{}'"
                )
            if "world_json" not in columns:
                connection.execute(
                    "ALTER TABLE companion_state ADD COLUMN world_json TEXT NOT NULL DEFAULT '{}'"
                )

    def append(
        self,
        companion_id: str,
        role: str,
        content: str,
        *,
        importance: float = 0.5,
        tags: list[str] | None = None,
    ) -> None:
        clean = content.strip()
        if not clean:
            return
        now = datetime.now(UTC).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO memories(companion_id, role, content, importance, tags, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    companion_id,
                    role,
                    clean[:4000],
                    min(1.0, max(0.0, importance)),
                    json.dumps(tags or [], ensure_ascii=False),
                    now,
                ),
            )

    def recent(self, companion_id: str, limit: int) -> list[Memory]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT role, content, importance, created_at FROM memories "
                "WHERE companion_id = ? ORDER BY id DESC LIMIT ?",
                (companion_id, max(0, limit)),
            ).fetchall()
        return [Memory(**dict(row)) for row in reversed(rows)]

    def search(self, companion_id: str, query: str, limit: int) -> list[Memory]:
        """Trigram-Jaccard semantic retrieval with recency decay.

        Tokenizes the query into character trigrams (good for CJK and Latin
        alike) and scores each memory by Jaccard similarity × exp(-Δt / 30d).
        Much better recall than ``LIKE %token%`` on paraphrase.
        """
        query_trigrams = _trigrams(query)
        if not query_trigrams:
            return []
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT role, content, importance, created_at FROM memories "
                "WHERE companion_id = ? ORDER BY id DESC LIMIT 256",
                (companion_id,),
            ).fetchall()
        now = datetime.now(UTC)
        scored: list[tuple[float, Memory]] = []
        for row in rows:
            content = row["content"] or ""
            content_trigrams = _trigrams(content)
            if not content_trigrams:
                continue
            intersection = len(query_trigrams & content_trigrams)
            if intersection == 0:
                continue
            union = len(query_trigrams | content_trigrams)
            jaccard = intersection / union if union else 0.0
            recency = _recency_decay(row["created_at"], now)
            importance = float(row["importance"]) if isinstance(row["importance"], (int, float)) else 0.5
            score = jaccard * (0.5 + 0.5 * recency) * (0.6 + 0.4 * importance)
            scored.append((score, Memory(
                role=row["role"], content=content,
                importance=importance, created_at=row["created_at"],
            )))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [m for _, m in scored[: max(0, limit)]]

    def append_episode(
        self,
        companion_id: str,
        event_type: str,
        summary: str,
        *,
        outcome: str = "",
        salience: float = 0.5,
        location: dict[str, Any] | None = None,
        participants: list[str] | None = None,
    ) -> None:
        clean = summary.strip()
        if not clean:
            return
        now = datetime.now(UTC).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO episodes(companion_id, event_type, summary, outcome, salience, "
                "location_json, participants_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    companion_id,
                    str(event_type)[:64],
                    clean[:1200],
                    str(outcome)[:800],
                    min(1.0, max(0.0, float(salience))),
                    json.dumps(location or {}, ensure_ascii=False),
                    json.dumps(participants or [], ensure_ascii=False),
                    now,
                ),
            )

    def relevant_episodes(self, companion_id: str, query: str, limit: int) -> list[Episode]:
        """Trigram-Jaccard semantic retrieval over episode summaries.

        Falls back to salience ordering when the query is empty. Combines
        similarity × recency × salience so old important memories still surface
        but fresh on-topic ones win.
        """
        query_trigrams = _trigrams(query)
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT event_type, summary, outcome, salience, location_json, participants_json, created_at "
                "FROM episodes WHERE companion_id = ? "
                "ORDER BY salience DESC, id DESC LIMIT 256",
                (companion_id,),
            ).fetchall()
        now = datetime.now(UTC)
        scored: list[tuple[float, Episode]] = []
        for row in rows:
            summary = row["summary"] or ""
            outcome = row["outcome"] or ""
            text = summary + " " + outcome
            content_trigrams = _trigrams(text)
            similarity = 0.0
            if query_trigrams and content_trigrams:
                intersection = len(query_trigrams & content_trigrams)
                if intersection > 0:
                    similarity = intersection / len(query_trigrams | content_trigrams)
            elif not query_trigrams:
                similarity = 0.3  # neutral baseline when no query
            else:
                continue
            recency = _recency_decay(row["created_at"], now)
            salience = float(row["salience"]) if isinstance(row["salience"], (int, float)) else 0.5
            score = similarity * (0.4 + 0.6 * recency) + 0.15 * salience * recency
            location: dict[str, Any] = {}
            participants: list[str] = []
            try:
                parsed_location = json.loads(row["location_json"])
                if isinstance(parsed_location, dict):
                    location = parsed_location
            except (TypeError, json.JSONDecodeError):
                pass
            try:
                parsed_participants = json.loads(row["participants_json"])
                if isinstance(parsed_participants, list):
                    participants = [str(item)[:64] for item in parsed_participants[:8]]
            except (TypeError, json.JSONDecodeError):
                pass
            scored.append((score, Episode(
                event_type=row["event_type"], summary=summary, outcome=outcome,
                salience=salience, location=location,
                participants=participants, created_at=row["created_at"],
            )))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [e for _, e in scored[: max(0, limit)]]

    @staticmethod
    def _query_tokens(query: str) -> list[str]:
        # Retained for backward compat — unused now that search/relevant_episodes
        # use the module-level _trigrams helper. Kept as a small token list for
        # any external caller that depended on it.
        normalized = query
        for punctuation in "，。！？、,.!?;；:\n\t{}[]()\"'":
            normalized = normalized.replace(punctuation, " ")
        tokens: list[str] = []
        for part in normalized.split():
            if len(part) >= 2 and part not in tokens:
                tokens.append(part[:80])
        return tokens[:12]

    def get_state(self, companion_id: str, initial: dict[str, float]) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT mood, trust, affection, respect, current_goal, drives_json, mind_json, world_json, task_json, updated_at "
                "FROM companion_state WHERE companion_id = ?",
                (companion_id,),
            ).fetchone()
            if row:
                state = dict(row)
                drives = self._default_drives()
                try:
                    stored_drives = json.loads(state.pop("drives_json"))
                    if isinstance(stored_drives, dict):
                        for key, value in stored_drives.items():
                            if key in drives and isinstance(value, (int, float)):
                                drives[key] = min(1.0, max(0.0, float(value)))
                except (TypeError, json.JSONDecodeError):
                    pass
                state["drives"] = drives
                state["mind"] = self._default_mind()
                try:
                    stored_mind = json.loads(state.pop("mind_json"))
                    if isinstance(stored_mind, dict):
                        state["mind"].update(stored_mind)
                except (TypeError, json.JSONDecodeError):
                    pass
                state["world_model"] = self._default_world_model()
                try:
                    stored_world = json.loads(state.pop("world_json"))
                    if isinstance(stored_world, dict):
                        state["world_model"] = self._sanitize_world_model(stored_world)
                except (TypeError, json.JSONDecodeError):
                    pass
                state["task"] = self._default_task()
                try:
                    stored_task = json.loads(state.pop("task_json"))
                    if isinstance(stored_task, dict):
                        state["task"].update(stored_task)
                except (TypeError, json.JSONDecodeError):
                    pass
                return state
            state = {
                "mood": "平静",
                "trust": float(initial.get("initial_trust", 0.5)),
                "affection": float(initial.get("initial_affection", 0.5)),
                "respect": float(initial.get("initial_respect", 0.5)),
                "current_goal": "认识周围的世界",
                "drives": self._default_drives(),
                "mind": self._default_mind(),
                "world_model": self._default_world_model(),
                "task": self._default_task(),
                "updated_at": datetime.now(UTC).isoformat(),
            }
            connection.execute(
                "INSERT INTO companion_state "
                "(companion_id, mood, trust, affection, respect, current_goal, drives_json, mind_json, world_json, task_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    companion_id,
                    state["mood"],
                    state["trust"],
                    state["affection"],
                    state["respect"],
                    state["current_goal"],
                    json.dumps(state["drives"], ensure_ascii=False),
                    json.dumps(state["mind"], ensure_ascii=False),
                    json.dumps(state["world_model"], ensure_ascii=False),
                    json.dumps(state["task"], ensure_ascii=False),
                    state["updated_at"],
                ),
            )
            return state

    def update_state(self, companion_id: str, **changes: Any) -> dict[str, Any]:
        current = self.get_state(companion_id, {})
        for key in ("trust", "affection", "respect"):
            if key in changes:
                current[key] = min(1.0, max(0.0, float(changes[key])))
        for key in ("mood", "current_goal"):
            if key in changes and str(changes[key]).strip():
                current[key] = str(changes[key]).strip()[:200]
        if "drives" in changes and isinstance(changes["drives"], dict):
            drives = self._default_drives()
            drives.update(current.get("drives") if isinstance(current.get("drives"), dict) else {})
            for key in drives:
                value = changes["drives"].get(key, drives[key])
                if isinstance(value, (int, float)):
                    drives[key] = min(1.0, max(0.0, float(value)))
            current["drives"] = drives
        if "mind" in changes and isinstance(changes["mind"], dict):
            mind = self._default_mind()
            mind.update(current.get("mind") if isinstance(current.get("mind"), dict) else {})
            mind.update(changes["mind"])
            for key in ("boredom", "confidence", "independence", "focus"):
                if isinstance(mind.get(key), (int, float)):
                    mind[key] = min(1.0, max(0.0, float(mind[key])))
            recent = mind.get("recent_goals")
            mind["recent_goals"] = [str(goal)[:160] for goal in recent[-8:]] if isinstance(recent, list) else []
            preferences = mind.get("preferences")
            if not isinstance(preferences, dict):
                preferences = {}
            mind["preferences"] = {
                str(key)[:40]: min(1.0, max(0.0, float(value)))
                for key, value in preferences.items()
                if isinstance(value, (int, float))
            }
            mind["last_spoke_at"] = str(mind.get("last_spoke_at", ""))[:64]
            mind["reflection"] = str(mind.get("reflection", ""))[:300]
            current["mind"] = mind
        if "world_model" in changes and isinstance(changes["world_model"], dict):
            world_model = self._sanitize_world_model(changes["world_model"])
            current["world_model"] = world_model
        if "task" in changes and isinstance(changes["task"], dict):
            task = self._default_task()
            task.update(current.get("task") if isinstance(current.get("task"), dict) else {})
            task.update(changes["task"])
            task["id"] = str(task.get("id", ""))[:64]
            task["goal"] = str(task.get("goal", ""))[:200]
            task["source"] = str(task.get("source", "self"))[:24]
            task["priority"] = max(0, min(100, int(task.get("priority", 0) or 0)))
            task["status"] = str(task.get("status", "idle"))[:32]
            task["kind"] = str(task.get("kind", ""))[:64]
            task["target"] = str(task.get("target", ""))[:128]
            task["parameters"] = task.get("parameters") if isinstance(task.get("parameters"), dict) else {}
            queue = task.get("queue")
            task["queue"] = [item for item in queue[:24] if isinstance(item, dict)] \
                if isinstance(queue, list) else []
            history = task.get("history")
            task["history"] = [str(item)[:300] for item in history[-16:]] \
                if isinstance(history, list) else []
            recovery_counts = task.get("recovery_counts")
            task["recovery_counts"] = {
                str(key)[:200]: max(0, min(2, int(value or 0)))
                for key, value in recovery_counts.items()
                if isinstance(key, str) and isinstance(value, (int, float))
            } if isinstance(recovery_counts, dict) else {}
            task["steps"] = [str(step)[:200] for step in task.get("steps", [])[:24]] \
                if isinstance(task.get("steps"), list) else []
            task["step_index"] = max(0, min(len(task["steps"]), int(task.get("step_index", 0) or 0)))
            task["progress"] = max(0, int(task.get("progress", 0) or 0))
            task["target_count"] = max(0, min(256, int(task.get("target_count", 0) or 0)))
            task["attempts"] = max(0, min(100, int(task.get("attempts", 0) or 0)))
            task["last_result"] = str(task.get("last_result", ""))[:500]
            task["created_at"] = str(task.get("created_at", ""))[:64]
            task["updated_at"] = str(task.get("updated_at", ""))[:64]
            current["task"] = task
        current["updated_at"] = datetime.now(UTC).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO companion_state "
                "(companion_id, mood, trust, affection, respect, current_goal, drives_json, mind_json, world_json, task_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(companion_id) DO UPDATE SET mood=excluded.mood, trust=excluded.trust, "
                "affection=excluded.affection, respect=excluded.respect, "
                "current_goal=excluded.current_goal, drives_json=excluded.drives_json, mind_json=excluded.mind_json, "
                "world_json=excluded.world_json, task_json=excluded.task_json, "
                "updated_at=excluded.updated_at",
                (
                    companion_id,
                    current["mood"],
                    current["trust"],
                    current["affection"],
                    current["respect"],
                    current["current_goal"],
                    json.dumps(current.get("drives", self._default_drives()), ensure_ascii=False),
                    json.dumps(current.get("mind", self._default_mind()), ensure_ascii=False),
                    json.dumps(current.get("world_model", self._default_world_model()), ensure_ascii=False),
                    json.dumps(current.get("task", self._default_task()), ensure_ascii=False),
                    current["updated_at"],
                ),
            )
        return current

    @staticmethod
    def _default_drives() -> dict[str, float]:
        return {"social": 0.40, "curiosity": 0.62, "safety": 0.82, "energy": 0.78}

    @staticmethod
    def _default_mind() -> dict[str, Any]:
        return {
            "boredom": 0.18,
            "confidence": 0.58,
            "independence": 0.72,
            "focus": 0.35,
            "preferences": {
                "explore": 0.72,
                "gather": 0.58,
                "build": 0.52,
                "social": 0.68,
                "combat": 0.38,
            },
            "recent_goals": [],
            "last_spoke_at": "",
            "reflection": "",
        }

    @staticmethod
    def _default_world_model() -> dict[str, Any]:
        return {
            "dimension": "",
            "last_position": {},
            "last_player_position": {},
            "weather": "unknown",
            "time_phase": "unknown",
            "landmarks": {},
            "resources": {},
            "containers": [],
            "hazards": [],
            "inventory_summary": {},
            "recent_discoveries": [],
            "observation_count": 0,
            "updated_at": "",
        }

    @classmethod
    def _sanitize_world_model(cls, incoming: dict[str, Any]) -> dict[str, Any]:
        model = cls._default_world_model()
        model.update(incoming)
        model["dimension"] = str(model.get("dimension", ""))[:128]
        for key in ("last_position", "last_player_position"):
            value = model.get(key)
            model[key] = {
                axis: float(value[axis]) for axis in ("x", "y", "z")
                if isinstance(value, dict) and isinstance(value.get(axis), (int, float))
            }
        model["weather"] = str(model.get("weather", "unknown"))[:32]
        model["time_phase"] = str(model.get("time_phase", "unknown"))[:32]
        model["landmarks"] = dict(list(model.get("landmarks", {}).items())[-32:]) \
            if isinstance(model.get("landmarks"), dict) else {}
        model["resources"] = dict(list(model.get("resources", {}).items())[-48:]) \
            if isinstance(model.get("resources"), dict) else {}
        for key, limit in (("containers", 24), ("hazards", 24), ("recent_discoveries", 12)):
            value = model.get(key)
            model[key] = value[-limit:] if isinstance(value, list) else []
        inventory = model.get("inventory_summary")
        if not isinstance(inventory, dict):
            inventory = {}
        model["inventory_summary"] = {
            str(key)[:128]: max(0, int(value)) for key, value in inventory.items()
            if isinstance(value, (int, float))
        }
        model["observation_count"] = max(0, int(model.get("observation_count", 0) or 0))
        model["updated_at"] = str(model.get("updated_at", ""))[:64]
        return model

    @staticmethod
    def _default_task() -> dict[str, Any]:
        return {
            "id": "",
            "goal": "",
            "source": "self",
            "priority": 0,
            "status": "idle",
            "kind": "",
            "target": "",
            "parameters": {},
            "queue": [],
            "history": [],
            "steps": [],
            "step_index": 0,
            "progress": 0,
            "target_count": 0,
            "attempts": 0,
            "last_result": "",
            "created_at": "",
            "updated_at": "",
        }
