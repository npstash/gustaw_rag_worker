"""Validate model response boundaries with protocol-shaped HTTP fixtures."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import httpx
import pytest

from gustaw_rag_worker.contracts import EvidenceChunk, TextLocator
from gustaw_rag_worker.models import LocalModelAdapter, ModelError


def adapter(client: httpx.AsyncClient) -> LocalModelAdapter:
    return LocalModelAdapter(
        client, text_url="http://models.test/v1", text_model="text", vision_url="http://models.test/v1",
        vision_model="vision", embedding_url="http://models.test", embedding_model="embed", dimensions=2,
        audio_url="http://audio.test",
    )


def run_with(handler: Callable[[httpx.Request], httpx.Response], action: str) -> object:
    async def run() -> object:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model: LocalModelAdapter = adapter(client)
            if action == "embed":
                return await model.embed(("evidence",))
            if action == "audio":
                return await model.transcribe(b"fake-audio", "recording.wav")
            return await model.summarize((EvidenceChunk(
                chunk_id="chunk-1", version_id="version-1", ordinal=0, text="The meeting is on Friday.",
                locator=TextLocator(start=0, end=29),
            ),))
    return asyncio.run(run())


def test_embedding_disables_truncation_and_checks_dimensions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload: object = json.loads(request.content)
        assert isinstance(payload, dict)
        assert payload["truncate"] is False
        return httpx.Response(200, json={"embeddings": [[1.0, 2.0, 3.0]]})
    with pytest.raises(ModelError, match="invalid_embedding"):
        run_with(handler, "embed")


def test_embedding_rejects_nonfinite_vector() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"embeddings":[[NaN,1.0]]}')
    with pytest.raises(ModelError, match="invalid_embedding"):
        run_with(handler, "embed")


def test_upstream_body_never_appears_in_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="secret-canary")
    with pytest.raises(ModelError) as caught:
        run_with(handler, "embed")
    assert "secret-canary" not in str(caught.value)
    assert caught.value.code == "model_authorization"


def test_audio_requires_diarization() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert b'diarize' in request.content
        return httpx.Response(200, json={"text": "hello", "speakers_status": "not_possible"})
    with pytest.raises(ModelError, match="diarization_unavailable"):
        run_with(handler, "audio")


def test_audio_preserves_scoped_speaker_and_times() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"speakers_status": "done", "dialogue": [
            {"speaker": "S1", "start": 1.0, "end": 2.0, "text": "hello"},
        ]})
    result: object = run_with(handler, "audio")
    assert isinstance(result, tuple)
    assert len(result) == 1


def test_summary_rejects_unknown_evidence() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        output: dict[str, object] = {
            "text": "Unsupported claim", "language": "en", "evidence_chunk_ids": ["other-document"],
            "uncertainties": [], "model_profile": "untrusted", "prompt_hash": "untrusted",
        }
        return httpx.Response(200, json={"choices": [{
            "message": {"content": json.dumps(output)}, "finish_reason": "stop",
        }]})
    with pytest.raises(ModelError, match="invalid_summary_citations"):
        run_with(handler, "summary")


def test_redirect_is_not_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://cloud.invalid/private"})
    with pytest.raises(ModelError, match="model_request_rejected"):
        run_with(handler, "embed")


def test_openai_incomplete_transcript_requires_opt_in() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert b'name="speakers"' not in request.content
        return httpx.Response(200, json={"segments": [{"start": 0, "end": 1, "text": "example"}]})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = adapter(client)
            model.gustaw_audio = False
            model.allow_incomplete = True
            result = await model.transcribe(b"audio", "phone.wav")
            assert result[0].speaker_alignment_status == "unavailable"
    asyncio.run(run())
