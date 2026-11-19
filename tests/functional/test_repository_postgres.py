"""Check durable behavior against real PostgreSQL and pgvector."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from typing import Literal

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from gustaw_rag_worker.contracts import DocumentManifest, Embedding, EvidenceChunk, OriginalReference, Principal, SourceEvent, SourceKind, SourcePage, TextLocator
from gustaw_rag_worker.repository import CursorConflict, ImmutableConflict, PostgresRepository, QueueAtCapacity, StaleGeneration, StaleLease, document_id_for


@asynccontextmanager
async def repository(url: str) -> AsyncIterator[PostgresRepository]:
    engine = create_async_engine(url, hide_parameters=True)
    schema = "test_" + uuid4().hex
    repo = PostgresRepository(engine, schema)
    try:
        await repo.initialize()
        yield repo
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await engine.dispose()


def event(generation: int = 1, action: Literal["upsert", "delete", "deny"] = "upsert", key: str | None = None) -> SourceEvent:
    if action not in ("upsert", "delete", "deny"):
        raise ValueError("Invalid test action")
    return SourceEvent(source_id="source", account_id="account", event_key=key or f"event-{generation}-{action}",
                       native_id="native", action=action, revision="revision", observed_at=datetime.now(timezone.utc),
                       source_generation=generation, kind=SourceKind.MAIL,
                       original_reference=OriginalReference(kind=SourceKind.MAIL, account_id="account", native_id="native", display_name="Mail", uri_or_path="https://mail.test/message"))


def page(item: SourceEvent, cursor: str | None = None, next_cursor: str | None = None) -> SourcePage:
    return SourcePage(source_id="source", account_id="account", events=(item,), expected_cursor=cursor, next_cursor=next_cursor)


def version(item: SourceEvent) -> tuple[DocumentManifest, tuple[EvidenceChunk, ...], tuple[Embedding, ...]]:
    version_id = f"version-{item.source_generation}"
    manifest = DocumentManifest(document_id=document_id_for("source", "native"), version_id=version_id,
                                account_id="account", source_id="source", kind=SourceKind.MAIL,
                                original_reference=item.original_reference, artifact_hashes=("a" * 64,),
                                processing_profile="profile", source_revision=item.revision,
                                source_generation=item.source_generation, extracted_text="Evidence about Friday")
    chunk = EvidenceChunk(chunk_id=f"chunk-{item.source_generation}", version_id=version_id, ordinal=0,
                          text="Evidence about Friday", locator=TextLocator(start=0, end=21))
    embedding = Embedding(chunk_id=chunk.chunk_id, profile_id="embedding-profile", values=(1.0, 0.0))
    return manifest, (chunk,), (embedding,)


async def authorize(repo: PostgresRepository) -> Principal:
    principal = Principal(principal_id="reader")
    await repo.provision_principal("reader", "a" * 64, datetime.now(timezone.utc) + timedelta(days=1))
    await repo.grant("reader", "source")
    return principal


def test_page_cursor_transaction_and_replay(postgres_url: str) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            item = event()
            await repo.commit_page(page(item, next_cursor="one"))
            with pytest.raises(QueueAtCapacity):
                await repo.commit_page(page(event(2), cursor="one", next_cursor="held"), queue_high_water=1)
            assert await repo.source_cursor("source") == "one"
            replay = item.model_copy(update={"observed_at": datetime.now(timezone.utc)})
            await repo.commit_page(page(replay, cursor="one", next_cursor="two"))
            assert await repo.source_cursor("source") == "two"
            with pytest.raises(CursorConflict):
                await repo.commit_page(page(event(2), cursor="wrong", next_cursor="three"))
            assert await repo.source_cursor("source") == "two"
            assert await repo.job_counts() == {"pending": 1}
            changed = item.model_copy(update={"revision": "changed"})
            with pytest.raises(ImmutableConflict):
                await repo.commit_page(page(changed, cursor="two", next_cursor="three"))
            assert await repo.source_cursor("source") == "two"
    asyncio.run(run())


def test_fenced_publication_acl_and_tombstones(postgres_url: str) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            item = event()
            await repo.commit_page(page(item))
            lease = await repo.claim_job("worker", 120)
            assert lease is not None
            principal = await authorize(repo)
            manifest, chunks, embeddings = version(item)
            await repo.stage_version(manifest, chunks, embeddings)
            assert await repo.read_document(principal, manifest.document_id) is None
            await repo.publish_version(manifest.version_id, lease)
            await repo.complete_job(lease)
            assert await repo.read_document(principal, manifest.document_id) == manifest
            assert await repo.read_document(Principal(principal_id="unknown"), manifest.document_id) is None
            candidates = await repo.search_candidates(principal, "Friday", embeddings[0], 10)
            assert len(candidates) == 1
            assert candidates[0].manifest.extracted_text == ""
            await repo.commit_page(page(event(2, "deny")))
            assert await repo.read_document(principal, manifest.document_id) is None
            await repo.commit_page(page(event(2, "upsert")))
            assert await repo.read_document(principal, manifest.document_id) is None
            assert await repo.claim_job("worker", 120) is None
            revived = event(3)
            await repo.commit_page(page(revived))
            lease2 = await repo.claim_job("worker", 120)
            assert lease2 is not None
            manifest2, chunks2, embeddings2 = version(revived)
            await repo.stage_version(manifest2, chunks2, embeddings2)
            await repo.publish_version(manifest2.version_id, lease2)
            assert await repo.read_document(principal, manifest.document_id) == manifest2
            await repo.provision_principal("reader", "b" * 64, datetime.now(timezone.utc) + timedelta(days=1), source_ids=())
            assert await repo.authenticate("a" * 64) is None
            assert await repo.authenticate("b" * 64) == principal
            assert await repo.source_status(principal) == ()
            await repo.revoke_principal("reader")
            assert await repo.read_document(principal, manifest.document_id) is None
            assert await repo.source_status(principal) == ()
    asyncio.run(run())


def test_expired_lease_and_changed_generation_cannot_publish(postgres_url: str) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            item = event()
            await repo.commit_page(page(item))
            old = await repo.claim_job("worker-old", 120)
            assert old is not None
            manifest, chunks, embeddings = version(item)
            await repo.stage_version(manifest, chunks, embeddings)
            async with repo.engine.begin() as connection:
                await connection.execute(text(f"UPDATE {repo.schema}.jobs SET expires_at=clock_timestamp()-interval '1 second'"))
            new = await repo.claim_job("worker-new", 120)
            assert new is not None and new.fencing_token > old.fencing_token
            with pytest.raises(StaleLease):
                await repo.publish_version(manifest.version_id, old)
            with pytest.raises(StaleLease):
                await repo.complete_job(old)
            await repo.commit_page(page(event(2, "delete")))
            with pytest.raises(StaleGeneration):
                await repo.publish_version(manifest.version_id, new)
    asyncio.run(run())


def test_immutable_versions_lexical_fallback_and_snapshot(postgres_url: str) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            item = event()
            await repo.commit_page(page(item))
            lease = await repo.claim_job("worker", 120)
            assert lease is not None
            principal = await authorize(repo)
            manifest, chunks, _ = version(item)
            await repo.stage_version(manifest, chunks, ())
            await repo.stage_version(manifest, chunks, ())
            with pytest.raises(ImmutableConflict):
                await repo.stage_version(manifest, (chunks[0].model_copy(update={"text": "changed"}),), ())
            await repo.publish_version(manifest.version_id, lease)
            assert len(await repo.search_candidates(principal, "Friday", None, 1)) == 1
            async with repo.backup_snapshot() as snapshot:
                assert snapshot.artifact_hashes == ("a" * 64,)
                assert snapshot.snapshot_id
                mutation = asyncio.create_task(repo.set_source_access("source", False))
                await asyncio.sleep(0.05)
                assert not mutation.done()
            await asyncio.wait_for(mutation, 2)
            assert await repo.search_candidates(principal, "Friday", None, 1) == ()
    asyncio.run(run())


def test_lease_expiry_during_document_lock_rejects_publication(postgres_url: str) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            item = event()
            await repo.commit_page(page(item))
            lease = await repo.claim_job("worker", 1)
            assert lease is not None
            manifest, chunks, embeddings = version(item)
            await repo.stage_version(manifest, chunks, embeddings)
            async with repo.engine.begin() as blocker:
                await blocker.execute(text(f"SELECT id FROM {repo.schema}.documents FOR UPDATE"))
                publication = asyncio.create_task(repo.publish_version(manifest.version_id, lease))
                await asyncio.sleep(1.05)
                assert not publication.done()
            with pytest.raises(StaleLease):
                await publication
    asyncio.run(run())


class FixtureModel:
    def __init__(self, fail_embedding: bool = False) -> None:
        self.summary_calls: int = 0
        self.embed_calls: int = 0
        self.fail_embedding: bool = fail_embedding

    async def summarize(self, chunks: tuple[EvidenceChunk, ...]) -> Summary:
        self.summary_calls += 1
        return Summary(text="Friday evidence", language="en", evidence_chunk_ids=tuple(chunk.chunk_id for chunk in chunks),
                       uncertainties=("fixture uncertainty",), model_profile="fixture", prompt_hash="fixture")

    async def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        self.embed_calls += 1
        if self.fail_embedding:
            self.fail_embedding = False
            raise ModelError("model_unavailable", retryable=True)
        return tuple((1.0, 0.0) for _ in texts)

    async def describe(self, image: bytes, media_type: str) -> PhotoDescription:
        raise ModelError("unverified_model_capability")

    async def transcribe(self, audio: bytes, filename: str) -> tuple[TranscriptTurn, ...]:
        raise ModelError("diarization_unavailable")


class FixtureConnector:
    source_id: str = "source"
    account_id: str = "account"

    def __init__(self, item: SourceEvent) -> None:
        self.item: SourceEvent = item
        self.fetches: int = 0

    async def scan(self, cursor: str | None) -> SourcePage:
        return SourcePage(source_id=self.source_id, account_id=self.account_id,
                          events=(self.item,) if cursor is None else (), expected_cursor=cursor, next_cursor="done")

    async def fetch(self, item: SourceEvent) -> FetchedDocument:
        self.fetches += 1
        return FetchedDocument(content=b"Friday evidence", media_type="text/plain", extracted_text="Friday evidence")


from pathlib import Path
from pydantic import SecretStr
from gustaw_rag_worker.artifacts import FileArtifactStore
from gustaw_rag_worker.config import AppConfig, load_config
from gustaw_rag_worker.contracts import PhotoDescription, Summary, TranscriptTurn
from gustaw_rag_worker.models import ModelError
from gustaw_rag_worker.pipeline import WorkerPipeline, embedding_profile_id
from gustaw_rag_worker.sources import FetchedDocument
from gustaw_rag_worker.retrieval import ReadRequest, RetrievalError, RetrievalService, SearchRequest


def pipeline_config(root: Path) -> AppConfig:
    example = Path(__file__).resolve().parents[5] / "local/configs/gustaw_rag_worker/config.example.json"
    config = load_config(example, production=False)
    storage = config.storage.model_copy(update={"data_root": str(root)})
    ollama = config.models.ollama.model_copy(update={"embedding_dimensions": 2})
    models = config.models.model_copy(update={"ollama": ollama})
    return config.model_copy(update={"storage": storage, "models": models})


def test_pipeline_durable_checkpoints_resume_after_model_failure(postgres_url: str, tmp_path: Path) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            model = FixtureModel(fail_embedding=True)
            connector = FixtureConnector(event())
            config = pipeline_config(tmp_path)
            worker = WorkerPipeline(repo, FileArtifactStore(tmp_path / "artifacts"), {"source": connector}, model, config)
            assert await worker.run_once() == 1
            assert await repo.job_counts() == {"retry_wait": 1}
            async with repo.backup_snapshot() as snapshot:
                assert len(snapshot.artifact_hashes) == 4
            async with repo.engine.begin() as connection:
                await connection.execute(text(f"UPDATE {repo.schema}.jobs SET available_at=clock_timestamp()"))
            assert await worker.run_once() == 1
            assert await repo.job_counts() == {"done": 1}
            assert model.summary_calls == 1 and connector.fetches == 1
            principal = await authorize(repo)
            service = RetrievalService(repo, model, config.rag, embedding_profile_id(config), SecretStr("fixture-key-with-at-least-thirty-two-bytes"))
            response = await service.search(principal, SearchRequest(query="Friday", limit=1))
            assert len(response.results) == 1 and response.results[0].excerpt == "Friday evidence"
            assert response.retrieval_mode == "hybrid"
            assert response.next_cursor is not None
            next_page = await service.search(principal, SearchRequest(query="Friday", limit=1, cursor=response.next_cursor))
            assert next_page.results[0].warnings == ("synthetic_evidence",)
            with pytest.raises(RetrievalError, match="stale_cursor"):
                await service.search(Principal(principal_id="other"), SearchRequest(query="Friday", limit=1, cursor=response.next_cursor))
            read = await service.read_document(principal, ReadRequest(document_id=response.results[0].document_id, length=6))
            assert read.text == "Friday" and read.next_offset == 6
            serialized = response.model_dump_json()
            assert "cursor\":\"done" not in serialized
            assert "source_access" not in serialized
            model.fail_embedding = True
            degraded = await service.search(principal, SearchRequest(query="Friday"))
            assert degraded.retrieval_mode == "lexical_degraded"
            await repo.revoke_principal("reader")
            with pytest.raises(RetrievalError, match="stale_cursor"):
                await service.search(principal, SearchRequest(query="Friday", limit=1, cursor=response.next_cursor))
    asyncio.run(run())


def test_gateway_official_mcp_auth_schemas_and_status(postgres_url: str, tmp_path: Path) -> None:
    import hashlib
    import json
    import httpx
    from starlette.applications import Starlette
    from gustaw_rag_worker.gateway import create_gateway

    async def run() -> None:
        async with repository(postgres_url) as repo:
            config = pipeline_config(tmp_path)
            model = FixtureModel()
            connector = FixtureConnector(event())
            worker = WorkerPipeline(repo, FileArtifactStore(tmp_path / "artifacts"), {"source": connector}, model, config)
            await worker.run_once()
            await repo.provision_principal("reader", hashlib.sha256(b"fixture-token").hexdigest(), datetime.now(timezone.utc) + timedelta(days=1))
            await repo.grant("reader", "source")
            service = RetrievalService(repo, model, config.rag, embedding_profile_id(config), SecretStr("fixture-key-with-at-least-thirty-two-bytes"))
            mcp = config.mcp.model_copy(update={"allowed_hosts": ("gateway.test",), "request_bytes": 4096})
            gateway = create_gateway(service, repo, mcp)
            app = gateway.app
            assert isinstance(app, Starlette)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url="https://gateway.test") as client:
                    headers = {"authorization": "Bearer fixture-token", "accept": "application/json, text/event-stream", "mcp-protocol-version": "2025-11-25"}
                    initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
                    assert (await client.post("/mcp", json=initialize)).status_code == 401
                    initialized = await client.post("/mcp", json=initialize, headers=headers)
                    assert initialized.status_code == 200, initialized.text
                    listed = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=headers)
                    data = json.loads(listed.content)
                    assert {item["name"] for item in data["result"]["tools"]} == {"search", "read_document", "get_source", "source_status"}
                    assert all(item["inputSchema"]["additionalProperties"] is False for item in data["result"]["tools"])
                    status = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "source_status", "arguments": {}}}, headers=headers)
                    status_data = json.loads(status.content)["result"]
                    assert status_data["isError"] is False, status.text
                    assert status_data["structuredContent"]["sources"][0]["source_id"] == "source"
                    assert "cursor" not in status.text and "done" not in status.text
                    invalid = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "search", "arguments": {"query": "Friday", "unknown": "secret-value"}}}, headers=headers)
                    assert json.loads(invalid.content)["result"]["isError"] is True
                    assert "secret-value" not in invalid.text
                    assert (await client.post("/mcp", json=initialize, headers={**headers, "origin": "https://evil.test"})).status_code == 403
                    assert (await client.post("/mcp?token=fixture-token", json=initialize, headers=headers)).status_code == 400
                    assert (await client.post("/mcp", content=b"x" * 4097, headers=headers)).status_code == 413
                    assert (await client.get("/mcp", headers=headers)).status_code == 405
                    await repo.revoke_principal("reader")
                    assert (await client.post("/mcp", json=initialize, headers=headers)).status_code == 401
    asyncio.run(run())


def test_corpus_reindex_switches_atomically_and_supports_covered_rollback(postgres_url: str) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            first = event()
            second = first.model_copy(update={"native_id": "second", "event_key": "second",
                "original_reference": first.original_reference.model_copy(update={"native_id": "second"})})
            await repo.commit_page(SourcePage(source_id="source", account_id="account", events=(first, second), expected_cursor=None, next_cursor=None))
            manifests: dict[str, DocumentManifest] = {}
            for ordinal in range(2):
                lease = await repo.claim_job("initial", 120)
                assert lease is not None
                base, _, _ = version(lease.event)
                manifest = base.model_copy(update={"document_id": lease.document_id, "version_id": f"old-{ordinal}",
                    "original_reference": lease.event.original_reference})
                chunk = EvidenceChunk(chunk_id=f"old-{ordinal}", version_id=manifest.version_id, ordinal=0,
                                      text="Friday evidence", locator=TextLocator(end=15))
                await repo.stage_version(manifest, (chunk,), (Embedding(chunk_id=chunk.chunk_id, profile_id="old-embedding", values=(1.0, 0.0)),))
                await repo.publish_version(manifest.version_id, lease)
                await repo.complete_job(lease)
                manifests[lease.document_id] = manifest
            principal = await authorize(repo)
            target = "b" * 64
            assert await repo.reindex(target) == 2
            assert await repo.claim_job("old-profile-worker", 120, "profile") is None
            for ordinal in range(2):
                lease = await repo.claim_job("reindex", 120)
                assert lease is not None
                old = manifests[lease.document_id]
                updated = old.model_copy(update={"version_id": f"new-{ordinal}", "processing_profile": target})
                chunk = EvidenceChunk(chunk_id=f"new-{ordinal}", version_id=updated.version_id, ordinal=0,
                                      text="Friday evidence", locator=TextLocator(end=15))
                await repo.stage_version(updated, (chunk,), (Embedding(chunk_id=chunk.chunk_id, profile_id="new-embedding", values=(0.0, 1.0)),))
                await repo.publish_version(updated.version_id, lease)
                await repo.complete_job(lease)
                if ordinal == 0:
                    for identity, manifest in manifests.items():
                        assert await repo.read_document(principal, identity) == manifest
                    assert await repo.active_embedding_profile() == "old-embedding"
            assert await repo.active_embedding_profile() == "new-embedding"
            for identity in manifests:
                active = await repo.read_document(principal, identity)
                assert active is not None and active.processing_profile == target
            assert await repo.activate_profile("profile")
            assert await repo.active_embedding_profile() == "old-embedding"
            for identity, manifest in manifests.items():
                assert await repo.read_document(principal, identity) == manifest
            await repo.commit_page(page(event(2)))
            assert not await repo.activate_profile(target)
    asyncio.run(run())


def test_pipeline_adapts_batches_and_returns_read_locators(postgres_url: str, tmp_path: Path) -> None:
    class SmallContextModel(FixtureModel):
        async def summarize(self, chunks: tuple[EvidenceChunk, ...]) -> Summary:
            if len(chunks) > 2:
                raise ModelError("summary_input_too_large")
            return await super().summarize(chunks)

        async def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
            if len(texts) > 1:
                raise ModelError("embedding_input_too_large")
            return await super().embed(texts)

    class LongConnector(FixtureConnector):
        async def fetch(self, item: SourceEvent) -> FetchedDocument:
            self.fetches += 1
            return FetchedDocument(content=b"Friday " * 200, media_type="text/plain", extracted_text="Friday " * 200)

    async def run() -> None:
        async with repository(postgres_url) as repo:
            config = pipeline_config(tmp_path)
            model = SmallContextModel()
            worker = WorkerPipeline(repo, FileArtifactStore(tmp_path / "artifacts"), {"source": LongConnector(event())}, model, config)
            assert await worker.run_once() == 1
            assert await repo.job_counts() == {"done": 1}
            assert model.summary_calls > 1 and model.embed_calls > 1
            principal = await authorize(repo)
            service = RetrievalService(repo, model, config.rag, embedding_profile_id(config), SecretStr("fixture-key-with-at-least-thirty-two-bytes"))
            read = await service.read_document(principal, ReadRequest(document_id=document_id_for("source", "native"), length=100))
            assert read.locators and read.locators[0] == TextLocator(start=0, end=512)
            assert len(read.text) == 100
    asyncio.run(run())


def test_discovery_continues_during_model_work_and_pause_blocks_new_work(postgres_url: str, tmp_path: Path) -> None:
    async def run() -> None:
        started = asyncio.Event()
        scans = asyncio.Event()

        class SlowModel(FixtureModel):
            async def summarize(self, chunks: tuple[EvidenceChunk, ...]) -> Summary:
                started.set()
                await asyncio.Event().wait()
                return await super().summarize(chunks)

        class TrackingConnector(FixtureConnector):
            async def scan(self, cursor: str | None) -> SourcePage:
                if cursor is not None:
                    scans.set()
                return await super().scan(cursor)

        async with repository(postgres_url) as repo:
            config = pipeline_config(tmp_path)
            config = config.model_copy(update={"worker": config.worker.model_copy(update={"poll_seconds": 1, "lease_seconds": 2, "lease_renew_seconds": 1})})
            worker = WorkerPipeline(repo, FileArtifactStore(tmp_path / "artifacts"), {"source": TrackingConnector(event())}, SlowModel(), config)
            pause = tmp_path / ".paused"
            pause.touch()
            assert await worker.run_once() == 0
            assert await repo.job_counts() == {}
            pause.unlink()
            stop = asyncio.Event()
            running = asyncio.create_task(worker.run(stop))
            try:
                await asyncio.wait_for(started.wait(), 3)
                await asyncio.wait_for(scans.wait(), 3)
                assert await repo.job_counts() == {"leased": 1}
            finally:
                stop.set()
                await asyncio.wait_for(running, 3)
    asyncio.run(run())


def test_gateway_bounds_slow_authenticated_requests(postgres_url: str, tmp_path: Path) -> None:
    import hashlib
    import httpx
    from starlette.applications import Starlette
    from gustaw_rag_worker.gateway import create_gateway

    async def run() -> None:
        async with repository(postgres_url) as repo:
            config = pipeline_config(tmp_path)
            await repo.provision_principal("reader", hashlib.sha256(b"fixture-token").hexdigest(), datetime.now(timezone.utc) + timedelta(days=1))
            service = RetrievalService(repo, FixtureModel(), config.rag, "profile", SecretStr("fixture-key-with-at-least-thirty-two-bytes"))
            settings = config.mcp.model_copy(update={"allowed_hosts": ("gateway.test",), "request_timeout_seconds": 1,
                                                    "concurrent_requests_per_principal": 1})
            gateway = create_gateway(service, repo, settings)
            app = gateway.app
            assert isinstance(app, Starlette)
            received = asyncio.Event()

            async def slow_body() -> AsyncIterator[bytes]:
                received.set()
                yield b"{"
                await asyncio.sleep(2)
                yield b"}"

            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url="https://gateway.test") as client:
                    headers = {"authorization": "Bearer fixture-token", "content-type": "application/json", "accept": "application/json, text/event-stream"}
                    pending = asyncio.create_task(client.post("/mcp", content=slow_body(), headers=headers))
                    await received.wait()
                    assert (await client.post("/mcp", content=b"{}", headers=headers)).status_code == 429
                    assert (await pending).status_code == 408
    asyncio.run(run())


def test_concurrent_publication_and_removal_has_no_lock_cycle(postgres_url: str) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            item = event()
            await repo.commit_page(page(item))
            lease = await repo.claim_job("worker", 120)
            assert lease is not None
            manifest, chunks, embeddings = version(item)
            await repo.stage_version(manifest, chunks, embeddings)
            principal = await authorize(repo)
            outcomes = await asyncio.wait_for(asyncio.gather(repo.publish_version(manifest.version_id, lease),
                repo.commit_page(page(event(2, "delete"))), return_exceptions=True), 3)
            assert outcomes[1] is None
            assert outcomes[0] is None or isinstance(outcomes[0], (StaleGeneration, StaleLease))
            assert await repo.read_document(principal, manifest.document_id) is None
            assert await repo.job_counts() == {"superseded": 1}
    asyncio.run(run())


def test_account_revocation_hides_all_sources_but_model_auth_preserves_source_access(postgres_url: str, tmp_path: Path) -> None:
    class UnauthorizedModel(FixtureModel):
        async def summarize(self, chunks: tuple[EvidenceChunk, ...]) -> Summary:
            raise ModelError("model_authorization")

    async def run() -> None:
        async with repository(postgres_url) as repo:
            config = pipeline_config(tmp_path)
            worker = WorkerPipeline(repo, FileArtifactStore(tmp_path / "artifacts"), {"source": FixtureConnector(event())}, UnauthorizedModel(), config)
            await worker.run_once()
            principal = await authorize(repo)
            assert await repo.job_counts() == {"blocked_auth": 1}
            assert (await repo.source_status(principal))[0].status == "active"
            await repo.commit_page(SourcePage(source_id="other", account_id="account", events=(), expected_cursor=None, next_cursor=None))
            await repo.grant("reader", "other")
            await repo.set_account_access("account", False)
            assert {source.status for source in await repo.source_status(principal)} == {"blocked_auth"}
    asyncio.run(run())


def test_missing_storage_holds_cursor_and_publication(postgres_url: str, tmp_path: Path) -> None:
    from gustaw_rag_worker.storage import StorageError

    async def run() -> None:
        async with repository(postgres_url) as repo:
            connected = False

            def check() -> None:
                if not connected:
                    raise StorageError("disk disconnected")

            class DisconnectingConnector(FixtureConnector):
                async def fetch(self, item: SourceEvent) -> FetchedDocument:
                    nonlocal connected
                    result = await super().fetch(item)
                    connected = False
                    return result

            worker = WorkerPipeline(repo, FileArtifactStore(tmp_path / "artifacts"), {"source": DisconnectingConnector(event())},
                                    FixtureModel(), pipeline_config(tmp_path), storage_check=check)
            assert await worker.run_once() == 0
            assert await repo.job_counts() == {}
            connected = True
            assert await worker.run_once() == 1
            assert await repo.job_counts() == {"leased": 1}
            assert await repo.authorized_chunks(await authorize(repo)) == ()
            async with repo.backup_snapshot() as snapshot:
                assert snapshot.artifact_hashes == ()
    asyncio.run(run())

def test_page_over_queue_limit_resumes_after_restart(postgres_url: str) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            first = event()
            second = first.model_copy(update={"native_id": "second", "event_key": "second"})
            incoming = page(first, next_cursor="next").model_copy(update={"events": (first, second), "complete": True})
            await repo.commit_page(incoming, queue_high_water=1)
            assert await repo.job_counts() == {"pending": 1}
            recovered = PostgresRepository(repo.engine, repo.schema)
            pending = await recovered.pending_page("source")
            assert pending is not None and pending.expected_cursor == await recovered.source_cursor("source")
            assert pending.events == (second,)
            with pytest.raises(QueueAtCapacity):
                await recovered.commit_page(pending, queue_high_water=1)
            lease = await recovered.claim_job("worker", 60)
            assert lease is not None
            await recovered.complete_job(lease)
            await recovered.commit_page(pending, queue_high_water=1)
            assert await recovered.pending_page("source") is None
            assert await recovered.source_cursor("source") == "next"
            assert await recovered.job_counts() == {"done": 1, "pending": 1}
    asyncio.run(run())


def test_saturated_queue_rechecks_blocked_source(postgres_url: str, tmp_path: Path) -> None:
    async def run() -> None:
        async with repository(postgres_url) as repo:
            item = event()
            await repo.commit_page(page(item))
            principal = await authorize(repo)
            await repo.set_account_access("account", False)
            assert await repo.claim_job("worker", 60) is None
            config = pipeline_config(tmp_path)
            config = config.model_copy(update={"worker": config.worker.model_copy(update={"queue_high_water": 1})})
            worker = WorkerPipeline(repo, FileArtifactStore(tmp_path / "artifacts"), {"source": FixtureConnector(item)},
                                    FixtureModel(), config)
            assert await worker.run_once() == 1
            assert await repo.job_counts() == {"done": 1}
            assert await repo.authorized_chunks(principal) == ()
            await repo.commit_page(page(item, next_cursor="verified").model_copy(update={"complete": True}))
            assert await repo.authorized_chunks(principal)
    asyncio.run(run())
