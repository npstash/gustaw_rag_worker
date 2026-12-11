"""Run durable import stages with independent lease renewal."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import random
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Literal, Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

from maya_auth import CredentialStoreError

from gustaw_rag_worker.artifacts import ArtifactStore
from gustaw_rag_worker.config import AppConfig
from gustaw_rag_worker.contracts import AudioLocator, DocumentManifest, Embedding, EvidenceChunk, EvidenceLocator, JobLease, MailLocator, PhotoLocator, Record, SourceKind, Summary, TextLocator
from gustaw_rag_worker.media import MediaProcessor
from gustaw_rag_worker.models import ModelAdapter, ModelError
from gustaw_rag_worker.repository import CursorConflict, JobFailureState, QueueAtCapacity, Repository, StaleGeneration, StaleLease
from gustaw_rag_worker.sources import ExtractedEvidence, FetchedDocument, SourceConnector, SourceError


from gustaw_rag_worker.storage import StorageError


class Worker(Protocol):
    async def run_once(self) -> int: ...
    async def run(self, stop: asyncio.Event) -> None: ...


class EvidenceRecord(Record):
    text: str
    locator: EvidenceLocator
    extraction_kind: Literal["source", "visual_description"] = "source"


class FetchedRecord(Record):
    original_hash: str
    media_type: str
    extracted_text: str
    evidence: tuple[EvidenceRecord, ...]
    warnings: tuple[str, ...]


class ChunkRecord(Record):
    chunks: tuple[EvidenceChunk, ...]
    extracted_text: str
    warnings: tuple[str, ...]


class EmbeddingRecord(Record):
    embeddings: tuple[Embedding, ...]


def embedding_profile_id(config: AppConfig) -> str:
    payload = (config.models.ollama.embedding_digest, config.models.ollama.embedding_dimensions,
               "utf8-byte-upper-bound-v1", "provider-output")
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def processing_profile_id(config: AppConfig) -> str:
    payload = {"models": config.models.model_dump(mode="json"), "rag": config.rag.model_dump(mode="json"),
               "audio": config.audio.model_dump(mode="json"), "extractor": "evidence-v1"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _split_text(text: str, limit: int, overlap: int) -> tuple[tuple[str, int, int], ...]:
    """Use UTF-8 byte counts as a conservative token upper bound."""
    output: list[tuple[str, int, int]] = []
    start = 0
    while start < len(text):
        end = start
        used = 0
        while end < len(text):
            width = len(text[end].encode("utf-8"))
            if used + width > limit:
                break
            used += width
            end += 1
        if end == start:
            raise ValueError("Chunk limit cannot hold one character")
        output.append((text[start:end], start, end))
        if end == len(text):
            break
        following = end
        repeated = 0
        while following > start + 1 and repeated + len(text[following - 1].encode("utf-8")) <= overlap:
            following -= 1
            repeated += len(text[following].encode("utf-8"))
        start = following
    return tuple(output)


class WorkerPipeline:
    def __init__(self, repository: Repository, artifacts: ArtifactStore, connectors: Mapping[str, SourceConnector],
                 models: ModelAdapter, config: AppConfig, media: MediaProcessor | None = None,
                 storage_check: Callable[[], object] | None = None) -> None:
        self.repository: Repository = repository
        self.artifacts: ArtifactStore = artifacts
        self.connectors: Mapping[str, SourceConnector] = connectors
        self.models: ModelAdapter = models
        self.config: AppConfig = config
        self.storage_check: Callable[[], object] | None = storage_check
        self.media: MediaProcessor | None = media
        self.owner: str = str(uuid4())
        self.profile: str = processing_profile_id(config)
        self.embedding_profile: str = embedding_profile_id(config)
        self._models: asyncio.Semaphore = asyncio.Semaphore(config.worker.model_concurrency)
        self._sources: asyncio.Semaphore = asyncio.Semaphore(config.worker.concurrency)
        self._last_scan: dict[str, float] = {}

    async def run_once(self) -> int:
        if self._paused():
            return 0
        await self._discover()
        leases: list[JobLease] = []
        for _ in range(self.config.worker.concurrency):
            lease = await self.repository.claim_job(self.owner, self.config.worker.lease_seconds, self.profile)
            if lease is None:
                break
            leases.append(lease)
        if leases:
            await asyncio.gather(*(self._run_lease(lease) for lease in leases))
        return len(leases)

    async def _discover(self) -> None:
        await asyncio.gather(*(self._discover_source(source_id, connector) for source_id, connector in self.connectors.items()))

    async def _discover_source(self, source_id: str, connector: SourceConnector) -> None:
        if self._paused():
            return
        now = time.monotonic()
        if now - self._last_scan.get(source_id, float("-inf")) < self.config.worker.poll_seconds:
            return
        counts = await self.repository.job_counts()
        queued = sum(counts.get(state, 0) for state in ("pending", "retry_wait", "leased"))
        blocked = await self.repository.source_blocked(source_id)
        saturated = queued >= self.config.worker.queue_high_water
        if saturated and not blocked:
            return
        self._last_scan[source_id] = now
        try:
            async with self._sources:
                async with asyncio.timeout(self.config.worker.http_timeout_seconds):
                    cursor = await self.repository.source_cursor(source_id)
                    if cursor is not None and cursor.startswith("pending:"):
                        page = await self.repository.pending_page(source_id)
                        if page is None:
                            return
                        if blocked:
                            await connector.scan(page.next_cursor)
                    else:
                        page = await connector.scan(cursor)
                    self._check_storage()
                    if blocked:
                        await self.repository.begin_source_recovery(source_id, connector.account_id)
                    if saturated:
                        return
                    await self.repository.commit_page(page, queue_high_water=self.config.worker.queue_high_water)
        except (CredentialStoreError, SourceError) as error:
            if isinstance(error, CredentialStoreError) or error.code in ("blocked_authorization", "refresh_token_update_required", "oauth_account_mismatch"):
                await self.repository.set_account_access(connector.account_id, False)
            elif error.code == "source_access_denied":
                await self.repository.set_source_access(source_id, False)
        except (CursorConflict, StorageError, QueueAtCapacity, TimeoutError):
            return

    async def run(self, stop: asyncio.Event) -> None:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(self._poll_source(source_id, connector, stop)) for source_id, connector in self.connectors.items()]
            tasks.extend(group.create_task(self._work(stop)) for _ in range(self.config.worker.concurrency))
            await stop.wait()
            for task in tasks:
                task.cancel()

    async def _poll_source(self, source_id: str, connector: SourceConnector, stop: asyncio.Event) -> None:
        while not stop.is_set():
            await self._discover_source(source_id, connector)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=1)

    async def _work(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            lease = None if self._paused() else await self.repository.claim_job(self.owner, self.config.worker.lease_seconds, self.profile)
            if lease is None:
                with suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=1)
            else:
                await self._run_lease(lease)

    def _check_storage(self) -> None:
        if self.storage_check is not None:
            self.storage_check()

    def _paused(self) -> bool:
        try:
            self._check_storage()
        except StorageError:
            return True
        return (Path(self.config.storage.data_root) / ".paused").exists()

    async def _heartbeat(self, lease: JobLease) -> None:
        while True:
            await asyncio.sleep(self.config.worker.lease_renew_seconds)
            await self.repository.renew_lease(lease, self.config.worker.lease_seconds)

    async def _run_lease(self, lease: JobLease) -> None:
        work = asyncio.create_task(self._process(lease))
        renewal = asyncio.create_task(self._heartbeat(lease))
        try:
            done, _ = await asyncio.wait((work, renewal), return_when=asyncio.FIRST_COMPLETED)
            if renewal in done:
                await renewal
            await work
        except (StaleLease, StaleGeneration, StorageError):
            return
        except CredentialStoreError:
            await self._fail(lease, "credential_unavailable", "blocked_auth")
        except (ModelError, SourceError) as error:
            if error.code in ("source_access_denied", "source_not_found"):
                await self.repository.hide_document(lease.document_id, lease.event.source_generation)
                return
            if error.code in ("blocked_authorization", "refresh_token_update_required", "oauth_account_mismatch", "model_authorization"):
                await self._fail(lease, error.code, "blocked_auth")
                if isinstance(error, SourceError):
                    await self.repository.set_account_access(lease.event.account_id, False)
            elif error.code in ("diarization_unavailable", "media_decoder_unavailable", "unverified_model_capability",
                                "capability_unverified", "capability_expired", "capability_configuration_changed",
                                "agent_capability_unverified", "embedding_capability_mismatch",
                                "vision_capability_missing", "model_context_too_small", "broker_isolation_unverified"):
                await self._fail(lease, error.code, "blocked_capability")
            elif error.retryable and lease.attempts < self.config.worker.attempts:
                base = min(self.config.worker.backoff_max_seconds,
                           self.config.worker.backoff_initial_seconds * 2 ** (lease.attempts - 1))
                delay = max(1, math.ceil(random.uniform(base / 2, base)))
                retry_after = getattr(error, "retry_after_seconds", None)
                if isinstance(retry_after, (float, int)) and math.isfinite(retry_after):
                    delay = max(delay, math.ceil(retry_after))
                await self._fail(lease, error.code, "retry_wait", delay)
            else:
                await self._fail(lease, error.code, "dead_letter")
        except Exception:
            await self._fail(lease, "processing_failed", "dead_letter")
        finally:
            for task in (work, renewal):
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task

    async def _fail(self, lease: JobLease, code: str, state: JobFailureState, delay: int = 0) -> None:
        if state not in ("blocked_auth", "blocked_capability", "retry_wait", "dead_letter"):
            raise ValueError("Invalid job failure state")
        with suppress(StaleLease, StaleGeneration):
            await self.repository.fail_job(lease, code, state, delay)

    async def _save(self, lease: JobLease, stage: str, record: Record) -> str:
        self._check_storage()
        digest = await asyncio.to_thread(self.artifacts.put, record.model_dump_json().encode())
        await self.repository.save_checkpoint(lease, self.profile + "_" + stage, digest)
        return digest

    async def _checkpoint(self, lease: JobLease, stage: str) -> str | None:
        return await self.repository.checkpoint(lease, self.profile + "_" + stage)

    async def _process(self, lease: JobLease) -> None:
        connector = self.connectors.get(lease.event.source_id)
        if connector is None:
            raise SourceError("source_not_configured")
        version_id = str(uuid5(NAMESPACE_URL, json.dumps((lease.document_id, lease.event.revision,
                                                        lease.event.source_generation, self.profile))))
        fetched_hash = await self._checkpoint(lease, "fetched")
        if fetched_hash is None:
            fetched = await connector.fetch(lease.event)
            if len(fetched.content) > self.config.worker.source_max_bytes:
                raise SourceError("source_too_large")
            self._check_storage()
            original = await asyncio.to_thread(self.artifacts.put, fetched.content)
            await self.repository.save_checkpoint(lease, self.profile + "_original", original)
            captured = FetchedRecord(original_hash=original, media_type=fetched.media_type,
                                     extracted_text=fetched.extracted_text,
                                     evidence=tuple(EvidenceRecord(text=item.text, locator=item.locator) for item in fetched.evidence),
                                     warnings=fetched.warnings)
            fetched_hash = await self._save(lease, "fetched", captured)
        else:
            captured = FetchedRecord.model_validate_json(await asyncio.to_thread(self.artifacts.read, fetched_hash))
        extracted_hash = await self._checkpoint(lease, "extracted")
        if extracted_hash is None:
            extracted = await self._extract(lease, version_id, captured)
            extracted_hash = await self._save(lease, "extracted", extracted)
        else:
            extracted = ChunkRecord.model_validate_json(await asyncio.to_thread(self.artifacts.read, extracted_hash))
        summary_hash = await self._checkpoint(lease, "summarized")
        if summary_hash is None:
            async with self._models:
                summary = await self._summarize(extracted.chunks)
            summary_hash = await self._save(lease, "summarized", summary)
        else:
            summary = Summary.model_validate_json(await asyncio.to_thread(self.artifacts.read, summary_hash))
        chunks = extracted.chunks
        summary_chunks = self._chunks(version_id, (EvidenceRecord(text=summary.text, locator=TextLocator(end=len(summary.text))),),
                                      ("synthetic_evidence",), start_ordinal=len(chunks), extraction_kind="summary")
        chunks += summary_chunks
        embedding_hash = await self._checkpoint(lease, "embedded")
        if embedding_hash is None:
            embeddings: list[Embedding] = []
            async with self._models:
                for start in range(0, len(chunks), 8):
                    batch = chunks[start:start + 8]
                    values = await self._embed_batch(tuple(chunk.text for chunk in batch))
                    if len(values) != len(batch):
                        raise ModelError("invalid_embeddings")
                    for chunk, vector in zip(batch, values, strict=True):
                        if len(vector) != self.config.models.ollama.embedding_dimensions:
                            raise ModelError("invalid_embedding_dimensions_or_values")
                        embeddings.append(Embedding(chunk_id=chunk.chunk_id, profile_id=self.embedding_profile, values=vector))
            embedded = EmbeddingRecord(embeddings=tuple(embeddings))
            embedding_hash = await self._save(lease, "embedded", embedded)
        else:
            embedded = EmbeddingRecord.model_validate_json(await asyncio.to_thread(self.artifacts.read, embedding_hash))
        manifest = DocumentManifest(document_id=lease.document_id, version_id=version_id,
                                    account_id=lease.event.account_id, source_id=lease.event.source_id, kind=lease.event.kind,
                                    original_reference=lease.event.original_reference,
                                    artifact_hashes=(captured.original_hash, fetched_hash, extracted_hash, summary_hash, embedding_hash),
                                    processing_profile=self.profile, source_revision=lease.event.revision,
                                    source_generation=lease.event.source_generation, extracted_text=extracted.extracted_text,
                                    summary=summary.text, warnings=extracted.warnings, observed_at=lease.event.observed_at)
        self._check_storage()
        await self.repository.stage_version(manifest, chunks, embedded.embeddings)
        self._check_storage()
        await self.repository.publish_version(version_id, lease)
        await self.repository.complete_job(lease)

    async def _extract(self, lease: JobLease, version_id: str, captured: FetchedRecord) -> ChunkRecord:
        evidence = captured.evidence
        warnings = captured.warnings
        if lease.event.kind == SourceKind.AUDIO:
            content = await asyncio.to_thread(self.artifacts.read, captured.original_hash)
            async with self._models:
                turns = await self.media.audio(content) if self.media is not None else await self.models.transcribe(content, Path(lease.event.original_reference.uri_or_path).name)
            incomplete = not turns or any(turn.speaker_alignment_status == "unavailable" or not turn.speaker_label for turn in turns)
            if incomplete and not self.config.audio.allow_incomplete_diarization:
                raise ModelError("diarization_unavailable")
            if incomplete:
                warnings += ("diarization_incomplete",)
            if len({turn.part_id for turn in turns}) > 1:
                warnings += ("audio_part_overlap_unverified",)
            evidence = tuple(EvidenceRecord(text=turn.text, locator=AudioLocator(start_seconds=turn.start_seconds,
                             end_seconds=turn.end_seconds, speaker_label=turn.speaker_label, part_id=turn.part_id)) for turn in turns)
        elif lease.event.kind == SourceKind.PHOTO:
            content = await asyncio.to_thread(self.artifacts.read, captured.original_hash)
            async with self._models:
                normalized = await self.media.photo(content) if self.media is not None else content
                description = await self.models.describe(normalized, "image/jpeg" if self.media is not None else captured.media_type)
            locator = PhotoLocator(image_id=lease.event.native_id)
            evidence = (EvidenceRecord(text=description.visible_text, locator=locator),
                        EvidenceRecord(text="\n".join((description.description, *description.observed_objects)),
                                       locator=locator, extraction_kind="visual_description"))
            warnings += tuple("uncertain_inference: " + value for value in description.uncertain_inferences)
        elif not evidence and captured.extracted_text:
            evidence = (EvidenceRecord(text=captured.extracted_text, locator=TextLocator(end=len(captured.extracted_text))),)
        chunks = self._chunks(version_id, evidence, warnings)
        if not chunks:
            raise ModelError("empty_evidence")
        return ChunkRecord(chunks=chunks, extracted_text="\n".join(item.text for item in evidence), warnings=warnings)

    def _chunks(self, version_id: str, evidence: tuple[EvidenceRecord, ...], warnings: tuple[str, ...],
                start_ordinal: int = 0, extraction_kind: Literal["source", "summary", "visual_description"] = "source") -> tuple[EvidenceChunk, ...]:
        if extraction_kind not in ("source", "summary", "visual_description"):
            raise ValueError("Invalid extraction kind")
        chunks: list[EvidenceChunk] = []
        document_offset = 0
        for item in evidence:
            for text, start, end in _split_text(item.text, self.config.rag.chunk_tokens, self.config.rag.chunk_overlap):
                ordinal = start_ordinal + len(chunks)
                locator = item.locator
                if isinstance(locator, (MailLocator, TextLocator)):
                    locator = locator.model_copy(update={"start": locator.start + start, "end": locator.start + end})
                chunks.append(EvidenceChunk(chunk_id=f"{version_id}:{ordinal}", version_id=version_id, ordinal=ordinal,
                                            text=text, locator=locator, extraction_kind=item.extraction_kind if extraction_kind == "source" else extraction_kind,
                                            warnings=warnings, token_count=len(text.encode("utf-8")),
                                            normalized_start=document_offset + start if extraction_kind != "summary" else None,
                                            normalized_end=document_offset + end if extraction_kind != "summary" else None))
            document_offset += len(item.text) + 1
        return tuple(chunks)

    async def _summarize(self, chunks: tuple[EvidenceChunk, ...]) -> Summary:
        current = chunks
        citations: dict[str, tuple[str, ...]] = {chunk.chunk_id: (chunk.chunk_id,) for chunk in chunks}
        uncertainties: set[str] = set()
        while True:
            summaries: list[Summary] = []
            next_chunks: list[EvidenceChunk] = []
            next_citations: dict[str, tuple[str, ...]] = {}
            start = 0
            while start < len(current):
                size = min(8, len(current) - start)
                while True:
                    group = current[start:start + size]
                    try:
                        summary = await self.models.summarize(group)
                        break
                    except ModelError as error:
                        if error.code not in ("summary_input_too_large", "model_context_too_small") or size == 1:
                            raise
                        size = max(1, size // 2)
                uncertainties.update(summary.uncertainties)
                if not summary.evidence_chunk_ids or not set(summary.evidence_chunk_ids).issubset({chunk.chunk_id for chunk in group}):
                    raise ModelError("invalid_summary_citations")
                original_ids = tuple(sorted({original for key in summary.evidence_chunk_ids for original in citations[key]}))
                summary = summary.model_copy(update={"evidence_chunk_ids": original_ids})
                summaries.append(summary)
                identifier = f"reduce-{start}"
                next_chunks.append(EvidenceChunk(chunk_id=identifier, version_id=chunks[0].version_id, ordinal=len(next_chunks),
                                                 text=summary.text, locator=TextLocator(end=len(summary.text)), extraction_kind="summary"))
                next_citations[identifier] = original_ids
                start += size
            if len(summaries) == 1:
                return summaries[0].model_copy(update={"uncertainties": tuple(sorted(uncertainties))})
            if len(next_chunks) >= len(current):
                raise ModelError("model_context_too_small")
            current = tuple(next_chunks)
            citations = next_citations

    async def _embed_batch(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        try:
            return await self.models.embed(texts)
        except ModelError as error:
            if error.code not in ("embedding_input_too_large", "model_context_too_small") or len(texts) == 1:
                raise
            middle = len(texts) // 2
            return await self._embed_batch(texts[:middle]) + await self._embed_batch(texts[middle:])
