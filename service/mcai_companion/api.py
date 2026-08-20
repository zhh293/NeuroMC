from __future__ import annotations

import json
import logging
import secrets
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .agent import CompanionAgent
from .config import Settings, public_settings
from .models import GameContext
from .tools import ToolRegistry


LOGGER = logging.getLogger("mcai.api")


class CompanionServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, settings: Settings, agent: CompanionAgent, registry: ToolRegistry):
        super().__init__((settings.host, settings.port), CompanionHandler)
        self.settings = settings
        self.agent = agent
        self.registry = registry


class CompanionHandler(BaseHTTPRequestHandler):
    server: CompanionServer
    # HTTP/1.1 keeps the connection alive so Java's HttpClient doesn't trip
    # over a closed socket when reusing pooled connections (a common cause of
    # ClosedChannelException on the Java side).
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:  # noqa: N802
        try:
            self._handle_get()
        except Exception as error:  # noqa: BLE001 — last-resort guard so the
            # connection never closes mid-response and Java sees a clean 500.
            LOGGER.exception("unhandled error in GET %s", self.path)
            try:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": "internal_error", "detail": str(error)[:500],
                })
            except Exception:
                pass

    def do_POST(self) -> None:  # noqa: N802
        try:
            self._handle_post()
        except Exception as error:  # noqa: BLE001 — same last-resort guard.
            LOGGER.exception("unhandled error in POST %s", self.path)
            try:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "error": "internal_error", "detail": str(error)[:500],
                })
            except Exception:
                pass

    def _handle_get(self) -> None:
        route = urlsplit(self.path)
        if route.path == "/health":
            self._json(HTTPStatus.OK, {"status": "ok", "service": "mcai-companion", "version": "0.1.0"})
            return
        if not self._authorized():
            return
        if route.path == "/v1/config":
            self._json(HTTPStatus.OK, public_settings(self.server.settings))
            return
        if route.path == "/v1/actions":
            self._json(
                HTTPStatus.OK,
                {"actions": self.server.registry.public_specs(self.server.settings.allowed_actions)},
            )
            return
        if route.path == "/v1/state":
            companion_id = parse_qs(route.query).get("companion_id", ["lumi"])[0]
            initial = self.server.agent.character.get("relationship", {})
            state = self.server.agent.memory.get_state(companion_id, initial)
            self._json(HTTPStatus.OK, {"companion_id": companion_id, "state": state})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def _handle_post(self) -> None:
        if not self._authorized():
            return
        if self.path not in {"/v1/chat", "/v1/events", "/v1/decide", "/v1/results"}:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return
        payload = self._read_json()
        if payload is None:
            return
        if self.path == "/v1/chat":
            payload["event_type"] = "chat"
        context = GameContext.from_dict(payload)
        if self.path == "/v1/results":
            context.event_type = "action_result"
            self.server.agent.observe_result(context)
            response: dict[str, Any] = {
                "accepted": True,
                "request_id": context.request_id or str(uuid.uuid4()),
            }
            final_status = self._final_skill_status(context.message)
            if final_status:
                persisted = self.server.agent.memory.get_state(context.companion_id, {})
                task = persisted.get("task") if isinstance(persisted.get("task"), dict) else {}
                if task.get("status") == "queued":
                    context.event_type = "task_progressed" if final_status == "completed" else "task_replanned"
                else:
                    context.event_type = "task_completed" if final_status == "completed" else "task_failed"
                decision, warnings = self.server.agent.decide(context)
                response.update(decision.to_dict())
                response.update({"protocol_version": 1, "warnings": warnings})
            self._json(HTTPStatus.OK, response)
            return
        if context.event_type == "chat" and not context.message.strip():
            self._json(HTTPStatus.BAD_REQUEST, {"error": "message_required"})
            return
        if not context.request_id:
            context.request_id = str(uuid.uuid4())
        decision, warnings = self.server.agent.decide(context)
        response = decision.to_dict()
        response.update({"protocol_version": 1, "request_id": context.request_id, "warnings": warnings})
        self._json(HTTPStatus.OK, response)

    def _authorized(self) -> bool:
        expected = self.server.settings.shared_token
        if not expected:
            return True
        provided = self.headers.get("X-MCAI-Token", "")
        if secrets.compare_digest(expected, provided):
            return True
        self._json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
        return False

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 128 * 1024:
                raise ValueError("请求体大小不合法")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return payload
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json", "detail": str(error)})
            return None

    @staticmethod
    def _final_skill_status(message: str) -> str:
        try:
            payload = json.loads(message)
        except (TypeError, json.JSONDecodeError):
            return ""
        if not isinstance(payload, dict):
            return ""
        status = str(payload.get("status") or "").lower()
        return status if status in {"completed", "failed", "interrupted"} else ""

    def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, pattern: str, *args: object) -> None:
        LOGGER.info("%s - %s", self.client_address[0], pattern % args)


def serve_in_thread(server: CompanionServer) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, name="mcai-http", daemon=True)
    thread.start()
    return thread
