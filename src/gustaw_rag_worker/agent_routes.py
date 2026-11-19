"""Explicit OpenCode v1 text route and durable cloud usage limits."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx

from gustaw_rag_worker.models import ModelError


def reserve_cloud_request(path: Path, route: str, limit: int) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    try:
        with connection:
            connection.execute("CREATE TABLE IF NOT EXISTS quota(day text,route text,uses integer,PRIMARY KEY(day,route))")
            day = datetime.now(timezone.utc).date().isoformat()
            connection.execute("INSERT OR IGNORE INTO quota VALUES (?,?,0)", (day, route))
            if connection.execute("UPDATE quota SET uses=uses+1 WHERE day=? AND route=? AND uses<?",
                                  (day, route, limit)).rowcount != 1:
                raise ModelError("cloud_quota_exhausted", retryable=True)
    finally:
        connection.close()


class OpenCodeTransport(httpx.AsyncBaseTransport):
    """Translate a single text completion into an isolated OpenCode session."""

    def __init__(self, client: httpx.AsyncClient, url: str, model: str, agent: str) -> None:
        self.client: httpx.AsyncClient = client
        self.url: str = url.rstrip("/")
        self.model: str = model
        self.agent: str = agent

    async def _call(self, method: str, path: str, body: object = None) -> dict[str, object]:
        async with self.client.stream(method, self.url + path, json=body) as response:
            if not response.is_success:
                raise ModelError("agent_request_failed", retryable=response.status_code >= 500 or response.status_code == 429)
            output: bytearray = bytearray()
            async for part in response.aiter_bytes():
                if len(output) + len(part) > 1048576:
                    raise ModelError("agent_response_too_large")
                output.extend(part)
            payload: object = json.loads(output) if output else {}
            if isinstance(payload, bool) and method == "DELETE":
                return {}
            if not isinstance(payload, dict):
                raise ModelError("invalid_agent_output")
            return dict(payload)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        payload: object = json.loads(await request.aread())
        if not isinstance(payload, dict):
            raise ModelError("invalid_agent_input")
        created = await self._call("POST", "/session", {"title": "Gustaw document summary"})
        session = created.get("id")
        if not isinstance(session, str) or not session:
            raise ModelError("invalid_agent_session")
        path = "/session/" + quote(session, safe="")
        try:
            provider, separator, model = self.model.partition("/")
            if not separator or not model:
                raise ModelError("agent_model_requires_provider")
            reply = await self._call("POST", path + "/message", {"agent": self.agent,
                "model": {"providerID": provider, "modelID": model},
                "parts": [{"type": "text", "text": json.dumps(payload["messages"], ensure_ascii=False)}]})
            parts = reply.get("parts")
            if not isinstance(parts, list) or any(isinstance(item, dict) and item.get("type") == "tool" for item in parts):
                raise ModelError("invalid_agent_output")
            content = "".join(str(item["text"]) for item in parts if isinstance(item, dict) and item.get("type") == "text")
            return httpx.Response(200, json={"choices":[{"message":{"content":content},"finish_reason":"stop"}]})
        finally:
            await self._call("DELETE", path)
