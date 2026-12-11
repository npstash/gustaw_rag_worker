"""Compose validated secrets, source connectors, and model routes."""
from __future__ import annotations

import asyncio
import hashlib
import fcntl
import os
import time
import ipaddress
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import AwareDatetime, Field

from gustaw_rag_worker.agent_routes import OpenCodeTransport, reserve_cloud_request
from gustaw_rag_worker.broker import BrokerModelAdapter
from gustaw_rag_worker.config import AppConfig
from gustaw_rag_worker.contracts import EvidenceChunk, PhotoDescription, Record, Summary, TranscriptTurn
from gustaw_rag_worker.models import LocalModelAdapter, ModelAdapter, ModelError
from gustaw_rag_worker.sources import (
    GoogleDocsConnector, GoogleOAuth, GmailConnector, LocalRecordingConnector,
    NextcloudWebDAVConnector, SourceConnector,
)
from gustaw_rag_worker.credentials import Secrets


ModelOperation = Literal["summary", "vision", "audio", "embedding"]


class Capability(Record):
    endpoint: str
    model: str
    local: bool
    expires_at: AwareDatetime
    context_tokens: int = Field(ge=128)
    tools_disabled: bool = False
    vision: bool = False
    diarization: bool = False
    dimensions: int | None = None


class CapabilityEvidence(Record):
    configuration_sha256: str
    routes: dict[str, Capability]

    def require(self, name: str, endpoint: str, model: str, *, local_only: bool) -> Capability:
        capability: Capability | None = self.routes.get(name)
        if capability is None or capability.endpoint.rstrip("/") != endpoint.rstrip("/") or capability.model != model:
            raise ModelError("capability_unverified")
        if capability.expires_at <= datetime.now(timezone.utc):
            raise ModelError("capability_expired")
        if local_only and not capability.local:
            raise ModelError("cloud_route_forbidden")
        return capability


def load_capabilities(path: Path, config: AppConfig) -> CapabilityEvidence:
    try:
        evidence: CapabilityEvidence = CapabilityEvidence.model_validate_json(path.read_bytes())
    except (ValueError, OSError):
        raise ModelError("capability_unverified") from None
    fingerprint: str = hashlib.sha256(config.model_dump_json().encode()).hexdigest()
    if evidence.configuration_sha256 != fingerprint:
        raise ModelError("capability_configuration_changed")
    return evidence


def _summary_target(config: AppConfig) -> tuple[str, str]:
    models = config.models
    route = models.summary_route
    if route == "ollama":
        return models.ollama.base_url.rstrip("/") + "/v1", models.ollama.summary_model
    if route == "lm_studio":
        return models.lm_studio.base_url, models.lm_studio.summary_model
    if route == "broker_local":
        return models.broker.base_url, models.broker.agent
    if route == "claude":
        return models.broker.base_url, models.claude.agent
    if route == "cloudflare":
        return models.opencode.base_url, models.cloudflare.model
    return models.opencode.base_url, models.lm_studio.summary_model


def _route_input_budget(config: AppConfig, evidence: CapabilityEvidence, operation: ModelOperation) -> int:
    models = config.models
    if operation == "summary":
        endpoint, model = _summary_target(config)
        route = models.summary_route
        cloud = route in ("claude", "cloudflare")
        if cloud and not models.cloud_allowed:
            raise ModelError("cloud_route_forbidden")
        capability = evidence.require(operation, endpoint, model, local_only=not cloud)
        if route in ("opencode", "cloudflare") and (
            not capability.tools_disabled or models.opencode.api_profile != "v1"
        ):
            raise ModelError("agent_capability_unverified")
        if route in ("broker_local", "claude") and not capability.tools_disabled:
            raise ModelError("broker_isolation_unverified")
    elif operation == "vision":
        capability = evidence.require(operation, models.lm_studio.base_url, models.lm_studio.vision_model, local_only=True)
        if not capability.vision:
            raise ModelError("vision_capability_missing")
    elif operation == "audio":
        capability = evidence.require(operation, config.audio.base_url, config.audio.model, local_only=True)
        if not capability.diarization and not config.audio.allow_incomplete_diarization:
            raise ModelError("diarization_unavailable")
    else:
        capability = evidence.require(operation, models.ollama.base_url, models.ollama.embedding_model, local_only=True)
        if capability.dimensions != models.ollama.embedding_dimensions:
            raise ModelError("embedding_capability_mismatch")
    reserve = models.summary_output_tokens + 1024 if operation == "summary" else 256
    budget = capability.context_tokens - reserve
    if operation in ("summary", "embedding") and budget < config.rag.chunk_tokens:
        raise ModelError("model_context_too_small")
    return max(1, budget)


def validate_capabilities(path: Path, config: AppConfig) -> None:
    """Check evidence for each configured route without contacting services."""
    evidence = load_capabilities(path, config)
    operations: list[ModelOperation] = ["summary", "embedding"]
    if config.sources.nextcloud.enabled:
        operations.append("vision")
    if any(recording.enabled for recording in config.sources.recordings):
        operations.append("audio")
    for operation in operations:
        _route_input_budget(config, evidence, operation)


async def require_local_endpoint(endpoint: str) -> None:
    parsed = urlsplit(endpoint)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ModelError("invalid_model_endpoint")
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM,
        )
    except OSError:
        raise ModelError("model_unavailable", retryable=True) from None
    if not addresses or any(not ipaddress.ip_address(address[4][0]).is_private for address in addresses):
        raise ModelError("cloud_route_forbidden")


def _headers(secrets: Secrets, name: str | None) -> dict[str, str]:
    if name is None:
        return {}
    return {"Authorization": "Bearer " + secrets.get_secret(name=name)}


def connectors(config: AppConfig, secrets: Secrets, client: httpx.AsyncClient) -> dict[str, SourceConnector]:
    output: dict[str, SourceConnector] = {}
    for recording in config.sources.recordings:
        if recording.enabled:
            source: SourceConnector = LocalRecordingConnector(
                recording, stable_seconds=config.worker.file_stable_seconds,
                max_bytes=config.worker.source_max_bytes, missing_scans=config.worker.missing_complete_scans,
            )
            output[source.source_id] = source
    if config.sources.nextcloud.enabled:
        source = NextcloudWebDAVConnector(config.sources.nextcloud, client, secrets,
            max_bytes=config.worker.source_max_bytes, missing_scans=config.worker.missing_complete_scans)
        output[source.source_id] = source
    for account in config.sources.google.accounts:
        if account.gmail_enabled or account.docs_enabled:
            oauth: GoogleOAuth = GoogleOAuth(client, secrets, account, config.sources.google,
                                             max_bytes=config.worker.source_max_bytes)
            if account.gmail_enabled:
                source = GmailConnector(account, config.sources.google, oauth,
                    max_bytes=config.worker.source_max_bytes, missing_scans=config.worker.missing_complete_scans,
                    reconcile_seconds=config.worker.reconcile_seconds)
                output[source.source_id] = source
            if account.docs_enabled:
                source = GoogleDocsConnector(account, config.sources.google, oauth,
                    max_bytes=config.worker.source_max_bytes, missing_scans=config.worker.missing_complete_scans,
                    reconcile_seconds=config.worker.reconcile_seconds)
                output[source.source_id] = source
    return output


class PinnedLocalTransport(httpx.AsyncBaseTransport):
    """Connect directly to a validated private address and preserve TLS identity."""

    def __init__(self, verify: ssl.SSLContext | bool = True) -> None:
        self.transport: httpx.AsyncHTTPTransport = httpx.AsyncHTTPTransport(verify=verify, trust_env=False)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host: str = request.url.host
        try:
            addresses = await asyncio.get_running_loop().getaddrinfo(
                host, request.url.port or (443 if request.url.scheme == "https" else 80), type=socket.SOCK_STREAM,
            )
        except OSError:
            raise httpx.ConnectError("Local model address unavailable") from None
        candidates: tuple[str, ...] = tuple(str(item[4][0]) for item in addresses)
        if not candidates or any(not ipaddress.ip_address(value).is_private for value in candidates):
            raise httpx.ConnectError("Nonlocal model address rejected")
        extensions: dict[str, object] = dict(request.extensions)
        extensions["sni_hostname"] = host
        pinned: httpx.Request = httpx.Request(
            request.method, request.url.copy_with(host=candidates[0]), headers=request.headers,
            stream=request.stream, extensions=extensions,
        )
        return await self.transport.handle_async_request(pinned)

    async def aclose(self) -> None:
        await self.transport.aclose()


class ConfiguredModelAdapter:
    """Check each independent route immediately before its request."""

    def __init__(self, config: AppConfig, secrets: Secrets, capability_path: Path) -> None:
        self.config: AppConfig = config
        self.secrets: Secrets = secrets
        self.capability_path: Path = capability_path

    @asynccontextmanager
    async def _adapter(self, operation: ModelOperation) -> AsyncIterator[ModelAdapter]:
        async with model_slot(Path(self.config.storage.data_root) / ".model-slots",
                              self.config.worker.model_concurrency, self.config.worker.model_timeout_seconds):
            async with self._unlocked_adapter(operation) as adapter:
                yield adapter

    @asynccontextmanager
    async def _unlocked_adapter(self, operation: ModelOperation) -> AsyncIterator[ModelAdapter]:
        config: AppConfig = self.config
        evidence: CapabilityEvidence = load_capabilities(self.capability_path, config)
        budget: int = _route_input_budget(config, evidence, operation)
        route: str = config.models.summary_route
        text_url, text_model = _summary_target(config)
        text_headers: dict[str, str] = {}
        vision_headers: dict[str, str] = {}
        embedding_headers: dict[str, str] = {}
        audio_headers: dict[str, str] = {}
        if operation == "summary":
            if route == "ollama":
                text_headers = _headers(self.secrets, config.models.ollama.api_key_secret)
            elif route == "lm_studio":
                text_headers = _headers(self.secrets, config.models.lm_studio.api_key_secret)
            elif route in ("cloudflare", "claude"):
                cap = config.models.cloudflare.daily_request_cap if route == "cloudflare" else config.models.claude.daily_request_cap
                reserve_cloud_request(Path(config.storage.data_root) / "quotas" / "requests.db", route, cap)
        elif operation == "vision":
            vision_headers = _headers(self.secrets, config.models.lm_studio.api_key_secret)
        elif operation == "audio":
            audio_headers = _headers(self.secrets, config.audio.api_key_secret)
        else:
            embedding_headers = _headers(self.secrets, config.models.ollama.api_key_secret)
        async with httpx.AsyncClient(transport=PinnedLocalTransport(), trust_env=False,
                                     timeout=config.worker.http_timeout_seconds) as client:
            local: LocalModelAdapter = LocalModelAdapter(
                client, text_url=text_url, text_model=text_model,
                vision_url=config.models.lm_studio.base_url, vision_model=config.models.lm_studio.vision_model,
                embedding_url=config.models.ollama.base_url, embedding_model=config.models.ollama.embedding_model,
                dimensions=config.models.ollama.embedding_dimensions, audio_url=config.audio.base_url,
                audio_model=config.audio.model, gustaw_audio=config.audio.profile == "gustaw_extended",
                allow_incomplete=config.audio.allow_incomplete_diarization, output_tokens=config.models.summary_output_tokens,
                input_characters=budget, audio_max_bytes=config.audio.part_max_bytes,
                model_timeout=float(config.worker.model_timeout_seconds), audio_timeout=float(config.worker.audio_timeout_seconds),
                text_headers=text_headers, vision_headers=vision_headers,
                embedding_headers=embedding_headers, audio_headers=audio_headers,
            )
            if operation == "summary" and route in ("opencode", "cloudflare"):
                auth = httpx.BasicAuth(self.secrets.get_secret(name=config.models.opencode.username_secret),
                                       self.secrets.get_secret(name=config.models.opencode.password_secret))
                async with httpx.AsyncClient(transport=PinnedLocalTransport(), trust_env=False, auth=auth) as upstream:
                    async with httpx.AsyncClient(transport=OpenCodeTransport(upstream, text_url, text_model, config.models.broker.agent)) as translated:
                        local.client = translated
                        yield local
            elif operation == "summary" and route in ("broker_local", "claude"):
                broker_auth = httpx.BasicAuth(self.secrets.get_secret(name=config.models.broker.username_secret),
                                              self.secrets.get_secret(name=config.models.broker.password_secret))
                context: ssl.SSLContext = ssl.create_default_context(cafile=config.models.broker.ca_file)
                async with httpx.AsyncClient(transport=PinnedLocalTransport(context), trust_env=False,
                    auth=broker_auth) as broker_client:
                    yield BrokerModelAdapter(local, broker_client, base_url=config.models.broker.base_url,
                        agent=text_model, workspace=config.models.broker.workspace,
                        client_id=config.models.broker.client, state_root=Path(config.storage.data_root) / "broker-sessions",
                        isolation_verified=True)
            else:
                yield local

    async def summarize(self, chunks: tuple[EvidenceChunk, ...]) -> Summary:
        async with self._adapter("summary") as adapter:
            return await adapter.summarize(chunks)

    async def describe(self, image: bytes, media_type: str) -> PhotoDescription:
        async with self._adapter("vision") as adapter:
            return await adapter.describe(image, media_type)

    async def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        async with self._adapter("embedding") as adapter:
            return await adapter.embed(texts)

    async def transcribe(self, audio: bytes, filename: str) -> tuple[TranscriptTurn, ...]:
        async with self._adapter("audio") as adapter:
            return await adapter.transcribe(audio, filename)


@asynccontextmanager
async def model_runtime(config: AppConfig, secrets: Secrets,
                        capability_path: Path) -> AsyncIterator[ModelAdapter]:
    yield ConfiguredModelAdapter(config, secrets, capability_path)


@asynccontextmanager
async def model_slot(root: Path, count: int, timeout: float) -> AsyncIterator[None]:
    """Share bounded model slots across worker and retrieval processes."""
    if count < 1:
        raise ValueError("Model slot count must be positive")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    deadline: float = time.monotonic() + timeout
    held: int | None = None
    try:
        while held is None:
            for index in range(count):
                descriptor: int = os.open(root / str(index), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held = descriptor
                    break
                except BlockingIOError:
                    os.close(descriptor)
            if held is None:
                if time.monotonic() >= deadline:
                    raise ModelError("model_capacity_timeout", retryable=True)
                await asyncio.sleep(0.05)
        yield
    finally:
        if held is not None:
            fcntl.flock(held, fcntl.LOCK_UN)
            os.close(held)
