"""Retrieve authorized evidence with bounded ranks and signed cursors."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime
from typing import Literal, Protocol
from uuid import uuid4

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import Field, SecretStr, ValidationError

from gustaw_rag_worker.config import RagConfig
from gustaw_rag_worker.contracts import DocumentManifest, Embedding, EvidenceChunk, EvidenceLocator, JobLease, OriginalReference, Principal, RankedCandidate, Record, SearchFilters, SearchResult
from gustaw_rag_worker.models import ModelAdapter, ModelError
from gustaw_rag_worker.repository import Repository, RepositoryError


class RetrievalError(RuntimeError):
    def __init__(self, code: Literal["invalid_argument", "not_found", "dependency_unavailable", "stale_cursor"], retryable: bool = False) -> None:
        self.code: str = code
        self.retryable: bool = retryable
        self.correlation_id: str = str(uuid4())
        super().__init__(code)


class SearchRequest(Record):
    query: str = Field(min_length=1, max_length=16000)
    filters: SearchFilters = Field(default_factory=SearchFilters)
    limit: int | None = Field(default=None, ge=1, le=1000)
    cursor: str | None = Field(default=None, max_length=4096)


class SafeSourceStatus(Record):
    source_id: str
    account_id: str
    status: str
    last_access_at: datetime | None


class SearchResponse(Record):
    results: tuple[SearchResult, ...]
    next_cursor: str | None
    retrieval_mode: Literal["hybrid", "lexical_degraded"]
    freshness: tuple[SafeSourceStatus, ...]


class ReadRequest(Record):
    document_id: str = Field(min_length=1, max_length=256)
    version_id: str | None = Field(default=None, max_length=256)
    offset: int = Field(default=0, ge=0)
    length: int = Field(default=16000, ge=1, le=1000000)


class DocumentRead(Record):
    document_id: str
    version_id: str
    text: str
    summary: str
    offset: int
    next_offset: int | None
    original_reference: OriginalReference
    warnings: tuple[str, ...]
    locators: tuple[EvidenceLocator, ...]


class Retrieval(Protocol):
    async def search(self, principal: Principal, request: SearchRequest) -> SearchResponse: ...
    async def read_document(self, principal: Principal, request: ReadRequest) -> DocumentRead: ...
    async def get_source(self, principal: Principal, document_id: str) -> OriginalReference: ...
    async def source_status(self, principal: Principal, source_ids: tuple[str, ...] = ()) -> tuple[SafeSourceStatus, ...]: ...


class _Cursor(Record):
    principal_id: str
    binding: str
    generation: int
    offset: int = Field(ge=0)
    result_digest: str
    mode: Literal["hybrid", "lexical_degraded"]


class RetrievalService:
    def __init__(self, repository: Repository, models: ModelAdapter, config: RagConfig,
                 embedding_profile_id: str, cursor_key: SecretStr, read_max_characters: int = 16000) -> None:
        self.repository: Repository = repository
        self.models: ModelAdapter = models
        self.config: RagConfig = config
        self.embedding_profile: str = embedding_profile_id
        self._key: bytes = cursor_key.get_secret_value().encode()
        self.read_limit: int = read_max_characters
        if len(self._key) < 32 or self.read_limit <= 0:
            raise ValueError("Invalid retrieval security limits")

    def _encode_cursor(self, cursor: _Cursor) -> str:
        payload = cursor.model_dump_json().encode()
        signature = hmac.new(self._key, payload, hashlib.sha256).digest()
        return base64.urlsafe_b64encode(signature + payload).decode().rstrip("=")

    def _decode_cursor(self, value: str) -> _Cursor:
        try:
            raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
            signature, payload = raw[:32], raw[32:]
            expected = hmac.new(self._key, payload, hashlib.sha256).digest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError("Invalid signature")
            return _Cursor.model_validate_json(payload)
        except (ValueError, ValidationError):
            raise RetrievalError("stale_cursor") from None

    async def search(self, principal: Principal, request: SearchRequest) -> SearchResponse:
        limit = request.limit or self.config.search_default_limit
        if limit > self.config.search_max_limit or not request.query.strip():
            raise RetrievalError("invalid_argument")
        binding = hashlib.sha256(json.dumps((request.query, request.filters.model_dump(mode="json"), limit), sort_keys=True).encode()).hexdigest()
        cursor = self._decode_cursor(request.cursor) if request.cursor is not None else None
        generation = await self.repository.index_generation()
        if cursor is not None and (cursor.principal_id != principal.principal_id or cursor.binding != binding or cursor.generation != generation):
            raise RetrievalError("stale_cursor")
        embedded: Embedding | None = None
        mode: Literal["hybrid", "lexical_degraded"] = "hybrid"
        try:
            if await self.repository.active_embedding_profile() != self.embedding_profile:
                raise ModelError("embedding_profile_unavailable")
            values = await self.models.embed((request.query,))
            if len(values) != 1:
                raise ModelError("invalid_embeddings")
            embedded = Embedding(chunk_id="query", profile_id=self.embedding_profile, values=values[0])
        except (ModelError, ValidationError):
            mode = "lexical_degraded"
        try:
            candidates = await self.repository.search_candidates(principal, request.query, embedded,
                                                                  self.config.candidate_limit, filters=request.filters)
        except ValueError:
            if embedded is None:
                raise RetrievalError("invalid_argument") from None
            mode = "lexical_degraded"
            candidates = await self.repository.search_candidates(principal, request.query, None,
                                                                  self.config.candidate_limit, filters=request.filters)
        ranked: list[tuple[float, RankedCandidate]] = []
        for item in candidates:
            score = sum(1 / (self.config.rrf_k + rank) for rank in (item.lexical_rank, item.vector_rank) if rank is not None)
            ranked.append((score, item))
        ranked.sort(key=lambda item: (item[1].chunk.extraction_kind == "summary", -item[0], item[1].chunk.chunk_id))
        digest = hashlib.sha256(json.dumps([(item.chunk.chunk_id, score) for score, item in ranked]).encode()).hexdigest()
        if generation != await self.repository.index_generation():
            raise RetrievalError("stale_cursor", retryable=True)
        if cursor is not None and (cursor.mode != mode or cursor.result_digest != digest):
            raise RetrievalError("stale_cursor")
        offset = cursor.offset if cursor else 0
        if offset > len(ranked):
            raise RetrievalError("stale_cursor")
        selected = ranked[offset:offset + limit]
        results = tuple(SearchResult(document_id=item.manifest.document_id, version_id=item.manifest.version_id,
                                     chunk_id=item.chunk.chunk_id, excerpt=item.chunk.text, score=score,
                                     original_reference=item.manifest.original_reference, locator=item.chunk.locator,
                                     warnings=tuple(dict.fromkeys((*item.manifest.warnings, *item.chunk.warnings,
                                                                  *(("synthetic_evidence",) if item.chunk.extraction_kind == "summary" else ())))))
                        for score, item in selected)
        next_cursor = None
        if offset + limit < len(ranked):
            next_cursor = self._encode_cursor(_Cursor(principal_id=principal.principal_id, binding=binding,
                                                      generation=generation, offset=offset + limit, result_digest=digest, mode=mode))
        freshness = await self.source_status(principal, request.filters.source_ids)
        if request.filters.account_ids:
            freshness = tuple(item for item in freshness if item.account_id in request.filters.account_ids)
        return SearchResponse(results=results, next_cursor=next_cursor, retrieval_mode=mode, freshness=freshness)

    async def read_document(self, principal: Principal, request: ReadRequest) -> DocumentRead:
        if request.length > self.read_limit:
            raise RetrievalError("invalid_argument")
        manifest = await self.repository.read_excerpt(principal, request.document_id, request.offset, request.length + 1)
        if manifest is None or (request.version_id is not None and request.version_id != manifest.version_id):
            raise RetrievalError("not_found")
        text = manifest.extracted_text[:request.length]
        chunks = await self.repository.excerpt_chunks(principal, manifest.document_id, manifest.version_id, request.offset, request.length)
        warnings = manifest.warnings + (("locators_truncated",) if len(chunks) > 100 else ())
        return DocumentRead(document_id=manifest.document_id, version_id=manifest.version_id, text=text,
                            summary=manifest.summary[:request.length], offset=request.offset,
                            next_offset=request.offset + len(text) if len(manifest.extracted_text) > request.length else None,
                            original_reference=manifest.original_reference, warnings=warnings,
                            locators=tuple(chunk.locator for chunk in chunks[:100]))

    async def get_source(self, principal: Principal, document_id: str) -> OriginalReference:
        manifest = await self.repository.read_excerpt(principal, document_id, 0, 1)
        if manifest is None:
            raise RetrievalError("not_found")
        return manifest.original_reference

    async def source_status(self, principal: Principal, source_ids: tuple[str, ...] = ()) -> tuple[SafeSourceStatus, ...]:
        return tuple(SafeSourceStatus(source_id=item.source_id, account_id=item.account_id, status=item.status,
                                     last_access_at=item.last_access_at)
                     for item in await self.repository.source_status(principal)
                     if not source_ids or item.source_id in source_ids)


class SearchEnvelope(Record):
    principal: Principal
    request: SearchRequest


class ReadEnvelope(Record):
    principal: Principal
    request: ReadRequest


class SourceEnvelope(Record):
    principal: Principal
    document_id: str = Field(min_length=1, max_length=256)


class StatusEnvelope(Record):
    principal: Principal
    source_ids: tuple[str, ...] = ()


class StatusResponse(Record):
    sources: tuple[SafeSourceStatus, ...]


class StageEnvelope(Record):
    manifest: DocumentManifest
    chunks: tuple[EvidenceChunk, ...]
    embeddings: tuple[Embedding, ...]


class PublishEnvelope(Record):
    lease: JobLease


class HideEnvelope(Record):
    generation: int = Field(ge=1)


class HttpRetrievalClient:
    def __init__(self, client: httpx.AsyncClient, base_url: str) -> None:
        self.client: httpx.AsyncClient = client
        self.base_url: str = base_url.rstrip("/")
        parsed = httpx.URL(base_url)
        if parsed.scheme != "http" or parsed.host != "127.0.0.1":
            raise ValueError("Internal retrieval requires IPv4 loopback")

    async def _post(self, path: str, body: Record) -> bytes:
        try:
            response = await self.client.post(self.base_url + path, content=body.model_dump_json(), headers={"content-type": "application/json"}, follow_redirects=False)
        except httpx.HTTPError:
            raise RetrievalError("dependency_unavailable", retryable=True) from None
        if response.status_code == 404:
            raise RetrievalError("not_found")
        if response.status_code == 409:
            raise RetrievalError("stale_cursor")
        if response.status_code in (400, 422):
            raise RetrievalError("invalid_argument")
        if response.status_code != 200:
            raise RetrievalError("dependency_unavailable", retryable=True)
        return response.content

    async def search(self, principal: Principal, request: SearchRequest) -> SearchResponse:
        return SearchResponse.model_validate_json(await self._post("/internal/search", SearchEnvelope(principal=principal, request=request)))

    async def read_document(self, principal: Principal, request: ReadRequest) -> DocumentRead:
        return DocumentRead.model_validate_json(await self._post("/internal/read", ReadEnvelope(principal=principal, request=request)))

    async def get_source(self, principal: Principal, document_id: str) -> OriginalReference:
        return OriginalReference.model_validate_json(await self._post("/internal/source", SourceEnvelope(principal=principal, document_id=document_id)))

    async def source_status(self, principal: Principal, source_ids: tuple[str, ...] = ()) -> tuple[SafeSourceStatus, ...]:
        response = StatusResponse.model_validate_json(await self._post("/internal/status", StatusEnvelope(principal=principal, source_ids=source_ids)))
        return response.sources


def create_internal_app(service: Retrieval, repository: Repository) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(RetrievalError)
    async def retrieval_error(request: Request, error: RetrievalError) -> JSONResponse:
        status = {"not_found": 404, "stale_cursor": 409, "invalid_argument": 400}.get(error.code, 503)
        return JSONResponse({"code": error.code, "retryable": error.retryable, "correlation_id": error.correlation_id}, status_code=status)

    @app.exception_handler(RepositoryError)
    async def repository_error(request: Request, error: RepositoryError) -> JSONResponse:
        return JSONResponse({"code": "dependency_unavailable", "retryable": True, "correlation_id": str(uuid4())}, status_code=503)

    @app.post("/internal/search")
    async def search(body: SearchEnvelope) -> SearchResponse:
        return await service.search(body.principal, body.request)

    @app.post("/internal/read")
    async def read(body: ReadEnvelope) -> DocumentRead:
        return await service.read_document(body.principal, body.request)

    @app.post("/internal/source")
    async def source(body: SourceEnvelope) -> OriginalReference:
        return await service.get_source(body.principal, body.document_id)

    @app.post("/internal/status")
    async def status(body: StatusEnvelope) -> StatusResponse:
        return StatusResponse(sources=await service.source_status(body.principal, body.source_ids))

    @app.put("/internal/versions/{version_id}")
    async def stage(version_id: str, body: StageEnvelope) -> dict[str, bool]:
        if body.manifest.version_id != version_id:
            raise RetrievalError("invalid_argument")
        await repository.stage_version(body.manifest, body.chunks, body.embeddings)
        return {"staged": True}

    @app.post("/internal/versions/{version_id}/publish")
    async def publish(version_id: str, body: PublishEnvelope) -> dict[str, bool]:
        await repository.publish_version(version_id, body.lease)
        return {"published": True}

    @app.post("/internal/documents/{document_id}/hide")
    async def hide(document_id: str, body: HideEnvelope) -> dict[str, bool]:
        await repository.hide_document(document_id, body.generation)
        return {"hidden": True}

    @app.get("/internal/health")
    async def health() -> dict[str, str]:
        await repository.index_generation()
        return {"status": "ready"}

    return app
