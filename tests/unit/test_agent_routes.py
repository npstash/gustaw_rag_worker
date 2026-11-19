"""Check paid-route ceilings and OpenCode session cleanup."""
import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from gustaw_rag_worker.agent_routes import OpenCodeTransport, reserve_cloud_request
from gustaw_rag_worker.models import ModelError


def test_cloud_cap_survives_new_connection(tmp_path: Path) -> None:
    database = tmp_path / "limits"
    reserve_cloud_request(database, "claude", 1)
    with pytest.raises(ModelError, match="quota_exhausted"):
        reserve_cloud_request(database, "claude", 1)
    reserve_cloud_request(database, "cloudflare", 1)


def test_opencode_validates_output_and_cleans_session() -> None:
    methods: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(200, json=True)
        if request.url.path.endswith("/message"):
            return httpx.Response(200, json={"parts":[{"type":"text","text":"evidence"}]})
        return httpx.Response(200, json={"id":"new"})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as upstream:
            wrapper = OpenCodeTransport(upstream, "http://local.test", "local/model", "summary")
            async with httpx.AsyncClient(transport=wrapper) as client:
                response = await client.post("http://local.test/v1/chat/completions", json={"messages":[]})
                assert "evidence" in response.text
    asyncio.run(run())
    assert methods == ["POST", "POST", "DELETE"]


@pytest.mark.parametrize("interruption", ["none", "before_submit", "expired_session", "delete_failure"])
def test_broker_commits_reply_before_removing_session(tmp_path: Path, interruption: str) -> None:
    import json
    from gustaw_rag_worker.broker import BrokerModelAdapter
    from gustaw_rag_worker.contracts import EvidenceChunk, TextLocator
    from gustaw_rag_worker.models import LocalModelAdapter
    command: list[str] = []
    subscriptions: list[str] = []
    created: list[str] = []
    deletions: list[str] = []

    class Events(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            summary = {"text":"Friday","language":"en","evidence_chunk_ids":["c"],"uncertainties":[],
                       "model_profile":"untrusted","prompt_hash":"untrusted"}
            content = json.dumps({"command_id":command[-1],"message":json.dumps(summary)})
            yield ("event: reply\ndata: " + content + "\n\n").encode()

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            subscriptions.append(request.url.path)
            if interruption in ("before_submit", "expired_session") and len(subscriptions) == 1:
                raise httpx.ReadTimeout("synthetic interruption before command submission")
            return httpx.Response(200, stream=Events())
        if request.url.path.endswith("/commands"):
            command.append(str(json.loads(request.content)["id"]))
            raise httpx.ReadTimeout("synthetic lost acknowledgement")
        if request.method == "DELETE":
            deletions.append(request.url.path)
            if interruption == "delete_failure" and len(deletions) == 1:
                return httpx.Response(503)
            assert list(tmp_path.glob("*.result.json"))
            return httpx.Response(200)
        if request.method == "GET" and interruption == "expired_session":
            return httpx.Response(404)
        if request.method == "POST":
            created.append(request.url.path)
        return httpx.Response(201, json={"id":"session-1"})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            local = LocalModelAdapter(client, text_url="http://test", text_model="verified", vision_url="http://test",
                vision_model="vision", embedding_url="http://test", embedding_model="embed", dimensions=2, audio_url="http://test")
            model = BrokerModelAdapter(local, client, base_url="https://broker.test", agent="local", workspace="private",
                client_id="worker", state_root=tmp_path, isolation_verified=True)
            chunks = (EvidenceChunk(chunk_id="c", version_id="v", ordinal=0, text="Friday", locator=TextLocator(end=6)),)
            saved_command = ""
            if interruption in ("before_submit", "expired_session"):
                with pytest.raises(ModelError, match="broker_unavailable"):
                    await model.summarize(chunks)
                checkpoint = next(tmp_path.glob("*.session.json"))
                saved_command = str(json.loads(checkpoint.read_bytes())["command"])
            if interruption == "expired_session":
                with pytest.raises(ModelError, match="broker_session_missing"):
                    await model.summarize(chunks)
            summary = await model.summarize(chunks)
            assert await model.summarize(chunks) == summary
            assert summary.model_profile == "verified"
            assert len(created) == (2 if interruption == "expired_session" else 1)
            assert len(command) == 1
            assert not list(tmp_path.glob("*.session.json"))
            if interruption == "before_submit":
                assert command == [saved_command]
    asyncio.run(run())
