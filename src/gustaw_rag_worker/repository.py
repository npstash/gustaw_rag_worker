"""Persist source pages, fenced work, and authorized evidence in PostgreSQL."""
from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from typing import Literal, Protocol, cast
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text
from sqlalchemy.engine import RowMapping, URL
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from gustaw_rag_worker.config import DatabaseConfig
from gustaw_rag_worker.contracts import (
    BackupSnapshot, DocumentManifest, Embedding, EvidenceChunk, JobLease, Principal, SourceEvent,
    RankedCandidate, SearchFilters, SourcePage, SourceStatus, StoredChunk,
)
from gustaw_rag_worker.credentials import CredentialProvider


class RepositoryError(RuntimeError):
    pass


class CursorConflict(RepositoryError):
    pass


class StaleLease(RepositoryError):
    pass


class StaleGeneration(RepositoryError):
    pass


class QueueAtCapacity(RepositoryError):
    pass


class ImmutableConflict(RepositoryError):
    pass


JobFailureState = Literal["retry_wait", "blocked_capability", "blocked_auth", "dead_letter"]


class Repository(Protocol):
    async def initialize(self) -> None: ...
    async def commit_page(self, page: SourcePage, *, queue_high_water: int | None = None) -> None: ...
    async def source_cursor(self, source_id: str) -> str | None: ...
    async def pending_page(self, source_id: str) -> SourcePage | None: ...
    async def source_blocked(self, source_id: str) -> bool: ...
    async def begin_source_recovery(self, source_id: str, account_id: str) -> None: ...
    async def claim_job(self, owner: str, lease_seconds: int, processing_profile: str | None = None) -> JobLease | None: ...
    async def renew_lease(self, lease: JobLease, lease_seconds: int) -> JobLease: ...
    async def complete_job(self, lease: JobLease) -> None: ...
    async def fail_job(self, lease: JobLease, code: str, state: JobFailureState, delay_seconds: int = 0) -> None: ...
    async def stage_version(self, manifest: DocumentManifest, chunks: tuple[EvidenceChunk, ...], embeddings: tuple[Embedding, ...]) -> None: ...
    async def publish_version(self, version_id: str, lease: JobLease) -> None: ...
    async def hide_document(self, document_id: str, generation: int) -> None: ...
    async def authorized_chunks(self, principal: Principal, source_ids: tuple[str, ...] = ()) -> tuple[StoredChunk, ...]: ...
    async def read_document(self, principal: Principal, document_id: str) -> DocumentManifest | None: ...
    async def read_excerpt(self, principal: Principal, document_id: str, offset: int, length: int) -> DocumentManifest | None: ...
    async def excerpt_chunks(self, principal: Principal, document_id: str, version_id: str, offset: int, length: int) -> tuple[EvidenceChunk, ...]: ...
    async def source_status(self, principal: Principal) -> tuple[SourceStatus, ...]: ...
    async def authenticate(self, token_digest: str) -> Principal | None: ...
    async def provision_principal(self, principal_id: str, token_digest: str, expires_at: datetime, *, source_ids: tuple[str, ...] | None = None) -> None: ...
    async def revoke_principal(self, principal_id: str) -> None: ...
    async def grant(self, principal_id: str, source_id: str, permission: str = "read") -> None: ...
    async def set_source_access(self, source_id: str, allowed: bool) -> None: ...
    async def set_account_access(self, account_id: str, allowed: bool) -> None: ...
    async def index_generation(self) -> int: ...
    async def search_candidates(self, principal: Principal, query: str, query_embedding: Embedding | None,
                                candidate_limit: int, source_ids: tuple[str, ...] = (), filters: SearchFilters | None = None) -> tuple[RankedCandidate, ...]: ...
    def maintenance(self, exclusive: bool = False) -> AbstractAsyncContextManager[AsyncConnection]: ...
    def backup_snapshot(self) -> AbstractAsyncContextManager[BackupSnapshot]: ...
    async def checkpoint(self, lease: JobLease, stage: str) -> str | None: ...
    async def save_checkpoint(self, lease: JobLease, stage: str, artifact_hash: str) -> None: ...
    async def job_counts(self) -> dict[str, int]: ...
    async def retry_jobs(self, job_id: str | None = None) -> int: ...
    async def reindex(self, profile: str) -> int: ...
    async def active_embedding_profile(self) -> str | None: ...
    async def activate_profile(self, profile: str) -> bool: ...


def document_id_for(source_id: str, native_id: str) -> str:
    return str(uuid5(NAMESPACE_URL, json.dumps([source_id, native_id], separators=(",", ":"))))


def _string(row: RowMapping, key: str) -> str:
    value: object = row[key]
    if not isinstance(value, str):
        raise RepositoryError("Invalid stored string")
    return value


def _integer(row: RowMapping, key: str) -> int:
    value: object = row[key]
    if not isinstance(value, int):
        raise RepositoryError("Invalid stored integer")
    return value


def _timestamp(row: RowMapping, key: str) -> datetime:
    value: object = row[key]
    if not isinstance(value, datetime):
        raise RepositoryError("Invalid stored timestamp")
    return value


def _lease(row: RowMapping) -> JobLease:
    return JobLease(job_id=_string(row, "id"), document_id=_string(row, "document_id"),
                    event=SourceEvent.model_validate_json(_string(row, "event")),
                    owner=_string(row, "owner"), fencing_token=_integer(row, "fence"),
                    attempts=_integer(row, "attempts"), expires_at=_timestamp(row, "expires_at"),
                    processing_profile=cast(str | None, row["processing_profile"]))


def database_engine(config: DatabaseConfig, credentials: CredentialProvider) -> AsyncEngine:
    password = credentials.resolve(config.credential_ref).get("password")
    url = URL.create("postgresql+asyncpg", username=config.app_user, password=password,
                     host=config.host, port=config.port, database=config.name)
    return create_async_engine(url, pool_pre_ping=True, hide_parameters=True)


class PostgresRepository:
    def __init__(self, engine: AsyncEngine, schema: str = "rag", source_access_ttl_seconds: int = 86400) -> None:
        if re.fullmatch(r"[a-z_][a-z0-9_]*", schema) is None:
            raise ValueError("Invalid database schema")
        if engine.dialect.name != "postgresql":
            raise ValueError("The repository requires PostgreSQL")
        if source_access_ttl_seconds <= 0:
            raise ValueError("Source access lifetime must be positive")
        self.engine: AsyncEngine = engine
        self.schema: str = schema
        self.access_ttl: int = source_access_ttl_seconds

    def _sql(self, statement: str) -> str:
        return statement.replace("{s}", self.schema)

    @asynccontextmanager
    async def maintenance(self, exclusive: bool = False) -> AsyncIterator[AsyncConnection]:
        """Hold the schema lock during a write or an exclusive backup snapshot."""
        async with self.engine.begin() as connection:
            function = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
            await connection.execute(text(f"SELECT {function}(hashtext(:schema), 714032)"), {"schema": self.schema})
            await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:schema), 714033)"), {"schema": self.schema})
            yield connection

    @asynccontextmanager
    async def backup_snapshot(self) -> AsyncIterator[BackupSnapshot]:
        """Keep the exported snapshot open until the caller finishes its database dump."""
        async with self.engine.connect() as raw_connection:
            connection = await raw_connection.execution_options(isolation_level="REPEATABLE READ")
            async with connection.begin():
                await connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:schema), 714032)"), {"schema": self.schema})
                result = await connection.execute(text("SELECT pg_export_snapshot()"))
                snapshot_id: object = result.scalar_one()
                if not isinstance(snapshot_id, str):
                    raise RepositoryError("Invalid exported snapshot")
                manifests = await connection.execute(text(self._sql("SELECT manifest FROM {s}.versions")))
                hashes: set[str] = set()
                for row in manifests.mappings():
                    manifest = DocumentManifest.model_validate_json(_string(row, "manifest"))
                    hashes.update(manifest.artifact_hashes)
                checkpoints = await connection.execute(text(self._sql("SELECT artifact_hash FROM {s}.job_outputs")))
                for row in checkpoints.mappings():
                    hashes.add(_string(row, "artifact_hash"))
                generation = await connection.execute(text(self._sql("SELECT generation FROM {s}.index_state WHERE singleton")))
                index_generation: object = generation.scalar_one()
                if not isinstance(index_generation, int):
                    raise RepositoryError("Invalid index generation")
                yield BackupSnapshot(snapshot_id=snapshot_id, artifact_hashes=tuple(sorted(hashes)), index_generation=index_generation)

    async def initialize(self) -> None:
        """Create the schema with an administrative connection and preinstalled pgvector."""
        statements: tuple[str, ...] = (
            "CREATE SCHEMA IF NOT EXISTS {s}",
            "CREATE TABLE IF NOT EXISTS {s}.accounts (id text PRIMARY KEY, status text NOT NULL DEFAULT 'active')",
            "CREATE TABLE IF NOT EXISTS {s}.sources (id text PRIMARY KEY, account_id text NOT NULL REFERENCES {s}.accounts(id), cursor text, status text NOT NULL DEFAULT 'active', last_access_at timestamptz NOT NULL DEFAULT clock_timestamp(), scan_epoch bigint NOT NULL DEFAULT 0)",
            "ALTER TABLE {s}.sources ADD COLUMN IF NOT EXISTS pending_page text",
            "CREATE TABLE IF NOT EXISTS {s}.documents (id text PRIMARY KEY, source_id text NOT NULL REFERENCES {s}.sources(id), native_id text NOT NULL, generation bigint NOT NULL, revision text NOT NULL, active_version text, tombstone boolean NOT NULL DEFAULT false, UNIQUE(source_id,native_id))",
            "CREATE TABLE IF NOT EXISTS {s}.events (source_id text NOT NULL REFERENCES {s}.sources(id), event_key text NOT NULL, payload text NOT NULL, PRIMARY KEY(source_id,event_key))",
            "CREATE TABLE IF NOT EXISTS {s}.jobs (id text PRIMARY KEY, document_id text NOT NULL REFERENCES {s}.documents(id), event text NOT NULL, state text NOT NULL DEFAULT 'pending', attempts integer NOT NULL DEFAULT 0, owner text, fence bigint NOT NULL DEFAULT 0, expires_at timestamptz, available_at timestamptz NOT NULL DEFAULT clock_timestamp(), error_code text)",
            "CREATE INDEX IF NOT EXISTS jobs_pending ON {s}.jobs(state,available_at)",
            "ALTER TABLE {s}.jobs ADD COLUMN IF NOT EXISTS processing_profile text",
            "CREATE TABLE IF NOT EXISTS {s}.job_outputs (job_id text NOT NULL REFERENCES {s}.jobs(id), stage text NOT NULL, artifact_hash text NOT NULL, PRIMARY KEY(job_id,stage))",
            "CREATE TABLE IF NOT EXISTS {s}.versions (id text PRIMARY KEY, document_id text NOT NULL REFERENCES {s}.documents(id), manifest text NOT NULL, revision text NOT NULL, profile text NOT NULL, generation bigint NOT NULL, state text NOT NULL DEFAULT 'staged', UNIQUE(document_id,revision,profile,generation))",
            "CREATE TABLE IF NOT EXISTS {s}.chunks (id text PRIMARY KEY, version_id text NOT NULL REFERENCES {s}.versions(id), ordinal integer NOT NULL, payload text NOT NULL, lexical tsvector NOT NULL, UNIQUE(version_id,ordinal))",
            "CREATE INDEX IF NOT EXISTS chunks_lexical ON {s}.chunks USING gin(lexical)",
            "CREATE TABLE IF NOT EXISTS {s}.profiles (id text PRIMARY KEY, dimensions integer NOT NULL CHECK(dimensions>0))",
            "CREATE TABLE IF NOT EXISTS {s}.embeddings (chunk_id text PRIMARY KEY REFERENCES {s}.chunks(id), profile_id text NOT NULL REFERENCES {s}.profiles(id), payload text NOT NULL, vector vector NOT NULL)",
            "CREATE TABLE IF NOT EXISTS {s}.principals (id text PRIMARY KEY, token_digest text NOT NULL UNIQUE, expires_at timestamptz NOT NULL, enabled boolean NOT NULL DEFAULT true)",
            "CREATE TABLE IF NOT EXISTS {s}.grants (principal_id text NOT NULL REFERENCES {s}.principals(id), source_id text NOT NULL REFERENCES {s}.sources(id), permission text NOT NULL CHECK(permission='read'), PRIMARY KEY(principal_id,source_id,permission))",
            "CREATE TABLE IF NOT EXISTS {s}.index_state (singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton), generation bigint NOT NULL DEFAULT 0)",
            "ALTER TABLE {s}.index_state ADD COLUMN IF NOT EXISTS active_profile text",
            "ALTER TABLE {s}.index_state ADD COLUMN IF NOT EXISTS active_embedding_profile text",
            "ALTER TABLE {s}.index_state ADD COLUMN IF NOT EXISTS pending_profile text",
            "INSERT INTO {s}.index_state(singleton) VALUES(true) ON CONFLICT DO NOTHING",
            "CREATE TABLE IF NOT EXISTS {s}.backups (id text PRIMARY KEY, manifest_hash text NOT NULL, state text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp())",
            "CREATE TABLE IF NOT EXISTS {s}.audit (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, action text NOT NULL, subject_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT clock_timestamp())",
        )
        async with self.maintenance(exclusive=True) as connection:
            for statement in statements:
                await connection.execute(text(self._sql(statement)))

    async def _bump_generation(self, connection: AsyncConnection) -> None:
        await connection.execute(text(self._sql("UPDATE {s}.index_state SET generation=generation+1")))

    async def commit_page(self, page: SourcePage, *, queue_high_water: int | None = None) -> None:
        async with self.maintenance() as connection:
            remaining: SourcePage | None = None
            if queue_high_water is not None:
                queued = await connection.scalar(text(self._sql(
                    "SELECT count(*) FROM {s}.jobs WHERE state IN ('pending','retry_wait','leased')"
                )))
                if isinstance(queued, int) and queued >= queue_high_water:
                    raise QueueAtCapacity("Discovery is paused at the queue high-water mark")
                if isinstance(queued, int):
                    budget = queue_high_water - queued
                    admitted: list[SourceEvent] = []
                    deferred: list[SourceEvent] = []
                    for item in page.events:
                        if item.action == "upsert" and budget <= 0:
                            deferred.append(item)
                        else:
                            admitted.append(item)
                            if item.action == "upsert":
                                budget -= 1
                    if deferred:
                        checkpoint = "pending:" + str(uuid5(NAMESPACE_URL, json.dumps(
                            [page.source_id, page.expected_cursor, deferred[0].event_key])))
                        remaining = page.model_copy(update={"expected_cursor": checkpoint, "events": tuple(deferred)})
                        page = page.model_copy(update={"next_cursor": checkpoint, "events": tuple(admitted), "complete": False})
            await connection.execute(text(self._sql("INSERT INTO {s}.accounts(id) VALUES(:id) ON CONFLICT DO NOTHING")), {"id": page.account_id})
            await connection.execute(text(self._sql("INSERT INTO {s}.sources(id,account_id) VALUES(:id,:account) ON CONFLICT DO NOTHING")), {"id": page.source_id, "account": page.account_id})
            result = await connection.execute(text(self._sql("SELECT cursor,account_id,pending_page IS NOT NULL AS resuming FROM {s}.sources WHERE id=:id FOR UPDATE")), {"id": page.source_id})
            source = result.mappings().one()
            if source["account_id"] != page.account_id or source["cursor"] != page.expected_cursor:
                raise CursorConflict("Source cursor or account changed")
            for event in page.events:
                payload = event.model_dump_json()
                existing = await connection.execute(text(self._sql("SELECT payload FROM {s}.events WHERE source_id=:source AND event_key=:key")), {"source": page.source_id, "key": event.event_key})
                previous = existing.scalar_one_or_none()
                if previous is not None:
                    original = SourceEvent.model_validate_json(previous)
                    if original.model_dump(exclude={"observed_at"}) != event.model_dump(exclude={"observed_at"}):
                        raise ImmutableConflict("Event key has different content")
                    continue
                identity = document_id_for(event.source_id, event.native_id)
                await connection.execute(text(self._sql("INSERT INTO {s}.documents(id,source_id,native_id,generation,revision) VALUES(:id,:source,:native,0,'') ON CONFLICT DO NOTHING")), {"id": identity, "source": page.source_id, "native": event.native_id})
                document_result = await connection.execute(text(self._sql("SELECT generation,revision FROM {s}.documents WHERE id=:id FOR UPDATE")), {"id": identity})
                document = document_result.mappings().one()
                generation = _integer(document, "generation")
                if event.source_generation == generation and document["revision"] != event.revision:
                    raise StaleGeneration("Different revisions require a new generation")
                await connection.execute(text(self._sql("INSERT INTO {s}.events(source_id,event_key,payload) VALUES(:source,:key,:payload)")), {"source": page.source_id, "key": event.event_key, "payload": payload})
                if event.source_generation < generation:
                    continue
                hidden = event.action != "upsert"
                if event.source_generation == generation and not hidden:
                    continue
                await connection.execute(text(self._sql("UPDATE {s}.documents SET generation=:generation,revision=:revision,tombstone=:hidden,active_version=CASE WHEN :hidden THEN NULL ELSE active_version END WHERE id=:id")), {"id": identity, "generation": event.source_generation, "revision": event.revision, "hidden": hidden})
                await connection.execute(text(self._sql("UPDATE {s}.jobs SET state='superseded',owner=NULL,expires_at=NULL WHERE document_id=:document AND state IN ('pending','retry_wait','leased','blocked_auth','blocked_capability','dead_letter') AND (CAST(CAST(event AS jsonb)->>'source_generation' AS bigint)<:generation OR :hidden)")), {"document": identity, "generation": event.source_generation, "hidden": hidden})
                if hidden:
                    await self._bump_generation(connection)
                else:
                    job_id = str(uuid5(NAMESPACE_URL, json.dumps([page.source_id, event.event_key])))
                    await connection.execute(text(self._sql("INSERT INTO {s}.jobs(id,document_id,event) VALUES(:id,:document,:event) ON CONFLICT DO NOTHING")), {"id": job_id, "document": identity, "event": payload})
            fresh = not source["resuming"]
            await connection.execute(text(self._sql("""
                UPDATE {s}.sources SET cursor=:cursor,pending_page=:remaining,
                    last_access_at=CASE WHEN :fresh THEN clock_timestamp() ELSE last_access_at END,
                    status=CASE WHEN :fresh AND :complete=1 THEN 'active' ELSE status END,scan_epoch=scan_epoch+:complete
                WHERE id=:id""")), {"cursor": page.next_cursor, "remaining": remaining.model_dump_json() if remaining else None,
                                     "fresh": fresh, "id": page.source_id, "complete": int(page.complete)})
            if fresh:
                await connection.execute(text(self._sql("UPDATE {s}.accounts SET status='active' WHERE id=:id")), {"id": page.account_id})

    async def source_blocked(self, source_id: str) -> bool:
        async with self.engine.connect() as connection:
            value = await connection.scalar(text(self._sql("SELECT status='blocked_auth' FROM {s}.sources WHERE id=:id")), {"id": source_id})
            return value is True

    async def begin_source_recovery(self, source_id: str, account_id: str) -> None:
        async with self.maintenance() as connection:
            await connection.execute(text(self._sql("UPDATE {s}.sources SET status='recovering' WHERE id=:id AND account_id=:account AND status='blocked_auth'")), {"id": source_id, "account": account_id})
            await self._bump_generation(connection)

    async def pending_page(self, source_id: str) -> SourcePage | None:
        async with self.engine.connect() as connection:
            value = await connection.scalar(text(self._sql("SELECT pending_page FROM {s}.sources WHERE id=:id")), {"id": source_id})
            return SourcePage.model_validate_json(value) if isinstance(value, str) else None

    async def source_cursor(self, source_id: str) -> str | None:
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql("SELECT cursor FROM {s}.sources WHERE id=:id")), {"id": source_id})
            value: object = result.scalar_one_or_none()
            return value if isinstance(value, str) else None

    async def claim_job(self, owner: str, lease_seconds: int, processing_profile: str | None = None) -> JobLease | None:
        if not owner or lease_seconds <= 0:
            raise ValueError("Invalid lease request")
        statement = """WITH candidate AS (
            SELECT j.id FROM {s}.jobs j JOIN {s}.documents d ON d.id=j.document_id
            JOIN {s}.sources s ON s.id=d.source_id
            WHERE ((j.state IN ('pending','retry_wait') AND j.available_at<=clock_timestamp())
                OR (j.state='leased' AND j.expires_at<=clock_timestamp()))
            AND s.status IN ('active','recovering') AND NOT d.tombstone
            AND (j.processing_profile IS NULL OR CAST(:profile AS text) IS NULL OR j.processing_profile=:profile)
            AND CAST(CAST(j.event AS jsonb)->>'source_generation' AS bigint)=d.generation
            ORDER BY j.available_at,j.id FOR UPDATE OF j SKIP LOCKED LIMIT 1)
            UPDATE {s}.jobs j SET state='leased',owner=:owner,fence=fence+1,attempts=attempts+1,
            expires_at=clock_timestamp()+make_interval(secs=>:seconds)
            FROM candidate c WHERE j.id=c.id RETURNING j.*"""
        async with self.maintenance() as connection:
            await connection.execute(text(self._sql("UPDATE {s}.jobs j SET state='superseded' FROM {s}.documents d WHERE j.document_id=d.id AND j.state IN ('pending','retry_wait','leased') AND (CAST(CAST(j.event AS jsonb)->>'source_generation' AS bigint)<d.generation OR d.tombstone)")))
            result = await connection.execute(text(self._sql(statement)), {"owner": owner, "seconds": lease_seconds, "profile": processing_profile})
            row = result.mappings().one_or_none()
            return None if row is None else _lease(row)

    async def _check_lease(self, connection: AsyncConnection, lease: JobLease) -> None:
        generation = await connection.execute(text(self._sql("SELECT generation,tombstone FROM {s}.documents WHERE id=:id FOR UPDATE")), {"id": lease.document_id})
        row = generation.mappings().one_or_none()
        if row is None or row["generation"] != lease.event.source_generation or row["tombstone"]:
            raise StaleGeneration("Source generation changed")
        result = await connection.execute(text(self._sql("SELECT id FROM {s}.jobs WHERE id=:id AND document_id=:document AND owner=:owner AND fence=:fence AND state='leased' AND expires_at>clock_timestamp() FOR UPDATE")), {"id": lease.job_id, "document": lease.document_id, "owner": lease.owner, "fence": lease.fencing_token})
        if result.scalar_one_or_none() is None:
            raise StaleLease("Job lease has expired or changed")
        expiry = await connection.execute(text(self._sql("SELECT id FROM {s}.jobs WHERE id=:id AND expires_at>clock_timestamp()")), {"id": lease.job_id})
        if expiry.scalar_one_or_none() is None:
            raise StaleLease("Job lease expired during the lock wait")

    async def renew_lease(self, lease: JobLease, lease_seconds: int) -> JobLease:
        if lease_seconds <= 0:
            raise ValueError("Lease duration must be positive")
        async with self.maintenance() as connection:
            await self._check_lease(connection, lease)
            result = await connection.execute(text(self._sql("UPDATE {s}.jobs SET expires_at=clock_timestamp()+make_interval(secs=>:seconds) WHERE id=:id AND expires_at>clock_timestamp() RETURNING *")), {"id": lease.job_id, "seconds": lease_seconds})
            row = result.mappings().one_or_none()
            if row is None:
                raise StaleLease("Job lease expired before renewal")
            return _lease(row)

    async def complete_job(self, lease: JobLease) -> None:
        async with self.maintenance() as connection:
            await self._check_lease(connection, lease)
            result = await connection.execute(text(self._sql("UPDATE {s}.jobs SET state='done',owner=NULL,expires_at=NULL WHERE id=:id AND expires_at>clock_timestamp() RETURNING id")), {"id": lease.job_id})
            if result.scalar_one_or_none() is None:
                raise StaleLease("Job lease expired before completion")

    async def checkpoint(self, lease: JobLease, stage: str) -> str | None:
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql("SELECT artifact_hash FROM {s}.job_outputs WHERE job_id=:job AND stage=:stage")), {"job": lease.job_id, "stage": stage})
            value: object = result.scalar_one_or_none()
            return value if isinstance(value, str) else None

    async def save_checkpoint(self, lease: JobLease, stage: str, artifact_hash: str) -> None:
        if re.fullmatch(r"[a-z0-9_]{1,96}", stage) is None or re.fullmatch(r"[0-9a-f]{64}", artifact_hash) is None:
            raise ValueError("Invalid checkpoint")
        async with self.maintenance() as connection:
            await self._check_lease(connection, lease)
            result = await connection.execute(text(self._sql("INSERT INTO {s}.job_outputs(job_id,stage,artifact_hash) VALUES(:job,:stage,:hash) ON CONFLICT(job_id,stage) DO UPDATE SET artifact_hash={s}.job_outputs.artifact_hash RETURNING artifact_hash")), {"job": lease.job_id, "stage": stage, "hash": artifact_hash})
            if result.scalar_one() != artifact_hash:
                raise ImmutableConflict("Checkpoint content changed")

    async def fail_job(self, lease: JobLease, code: str, state: JobFailureState, delay_seconds: int = 0) -> None:
        if re.fullmatch(r"[a-z_]{1,64}", code) is None or delay_seconds < 0:
            raise ValueError("Invalid safe job error")
        async with self.maintenance() as connection:
            await self._check_lease(connection, lease)
            await connection.execute(text(self._sql("UPDATE {s}.jobs SET state=:state,error_code=:code,owner=NULL,expires_at=NULL,available_at=clock_timestamp()+make_interval(secs=>:delay) WHERE id=:id")), {"id": lease.job_id, "state": state, "code": code, "delay": delay_seconds})

    async def stage_version(self, manifest: DocumentManifest, chunks: tuple[EvidenceChunk, ...], embeddings: tuple[Embedding, ...]) -> None:
        if not chunks or len({chunk.chunk_id for chunk in chunks}) != len(chunks):
            raise ValueError("A version requires unique chunks")
        if sorted(chunk.ordinal for chunk in chunks) != list(range(len(chunks))):
            raise ValueError("Chunk ordinals must be contiguous")
        if {chunk.version_id for chunk in chunks} != {manifest.version_id}:
            raise ValueError("Chunk version mismatch")
        if embeddings and (len(embeddings) != len(chunks) or {item.chunk_id for item in embeddings} != {chunk.chunk_id for chunk in chunks}):
            raise ValueError("Each chunk requires one embedding")
        if embeddings and (len({item.profile_id for item in embeddings}) != 1 or len({len(item.values) for item in embeddings}) != 1):
            raise ValueError("Embedding profiles and dimensions must match")
        async with self.maintenance() as connection:
            document_result = await connection.execute(text(self._sql("SELECT d.generation,d.tombstone,d.source_id,d.revision,s.account_id FROM {s}.documents d JOIN {s}.sources s ON s.id=d.source_id WHERE d.id=:id FOR UPDATE OF d")), {"id": manifest.document_id})
            document = document_result.mappings().one_or_none()
            if document is None or document["generation"] != manifest.source_generation or document["tombstone"]:
                raise StaleGeneration("Source generation changed")
            if document["source_id"] != manifest.source_id or document["account_id"] != manifest.account_id:
                raise ValueError("Manifest partition mismatch")
            if document["revision"] != manifest.source_revision:
                raise StaleGeneration("Manifest revision changed")
            existing = await connection.execute(text(self._sql("SELECT manifest FROM {s}.versions WHERE id=:id")), {"id": manifest.version_id})
            previous: object = existing.scalar_one_or_none()
            if previous is not None:
                if previous != manifest.model_dump_json():
                    raise ImmutableConflict("Version content changed")
                stored = await connection.execute(text(self._sql("SELECT c.payload AS chunk,e.payload AS embedding FROM {s}.chunks c LEFT JOIN {s}.embeddings e ON e.chunk_id=c.id WHERE c.version_id=:id ORDER BY c.ordinal")), {"id": manifest.version_id})
                expected_embeddings = {item.chunk_id: item for item in embeddings}
                rows = stored.mappings().all()
                if len(rows) != len(chunks):
                    raise ImmutableConflict("Version chunks changed")
                for row, chunk in zip(rows, sorted(chunks, key=lambda item: item.ordinal), strict=True):
                    expected = expected_embeddings.get(chunk.chunk_id)
                    if row["chunk"] != chunk.model_dump_json() or row["embedding"] != (expected.model_dump_json() if expected else None):
                        raise ImmutableConflict("Version evidence changed")
                return
            await connection.execute(text(self._sql("INSERT INTO {s}.versions(id,document_id,manifest,revision,profile,generation) VALUES(:id,:document,:manifest,:revision,:profile,:generation)")), {"id": manifest.version_id, "document": manifest.document_id, "manifest": manifest.model_dump_json(), "revision": manifest.source_revision, "profile": manifest.processing_profile, "generation": manifest.source_generation})
            if embeddings:
                profile = embeddings[0]
                await connection.execute(text(self._sql("INSERT INTO {s}.profiles(id,dimensions) VALUES(:id,:dimensions) ON CONFLICT DO NOTHING")), {"id": profile.profile_id, "dimensions": len(profile.values)})
                dimensions = await connection.execute(text(self._sql("SELECT dimensions FROM {s}.profiles WHERE id=:id")), {"id": profile.profile_id})
                if dimensions.scalar_one() != len(profile.values):
                    raise ImmutableConflict("Embedding profile dimensions changed")
            for chunk in chunks:
                await connection.execute(text(self._sql("INSERT INTO {s}.chunks(id,version_id,ordinal,payload,lexical) VALUES(:id,:version,:ordinal,:payload,to_tsvector('simple',:content))")), {"id": chunk.chunk_id, "version": chunk.version_id, "ordinal": chunk.ordinal, "payload": chunk.model_dump_json(), "content": chunk.text})
            for embedding in embeddings:
                await connection.execute(text(self._sql("INSERT INTO {s}.embeddings(chunk_id,profile_id,payload,vector) VALUES(:chunk,:profile,:payload,CAST(:vector AS vector))")), {"chunk": embedding.chunk_id, "profile": embedding.profile_id, "payload": embedding.model_dump_json(), "vector": json.dumps(embedding.values)})

    async def publish_version(self, version_id: str, lease: JobLease) -> None:
        async with self.maintenance() as connection:
            state_result = await connection.execute(text(self._sql("SELECT active_profile,active_embedding_profile,pending_profile FROM {s}.index_state WHERE singleton FOR UPDATE")))
            state = state_result.mappings().one()
            await self._check_lease(connection, lease)
            result = await connection.execute(text(self._sql("SELECT document_id,generation,profile FROM {s}.versions WHERE id=:id FOR UPDATE")), {"id": version_id})
            version = result.mappings().one_or_none()
            if version is None or version["document_id"] != lease.document_id or version["generation"] != lease.event.source_generation:
                raise StaleGeneration("Version does not match the current lease")
            profile = _string(version, "profile")
            if state["active_profile"] is not None and state["active_profile"] != profile:
                if state["pending_profile"] != profile:
                    raise RepositoryError("Profile requires a corpus reindex")
                ready = await connection.execute(text(self._sql("UPDATE {s}.versions SET state='ready' WHERE id=:id AND EXISTS(SELECT 1 FROM {s}.jobs WHERE id=:job AND expires_at>clock_timestamp()) RETURNING id")), {"id": version_id, "job": lease.job_id})
                if ready.scalar_one_or_none() is None:
                    raise StaleLease("Job lease expired before publication")
                await self._activate_profile(connection, profile, lease)
                return
            published = await connection.execute(text(self._sql("UPDATE {s}.documents SET active_version=:version WHERE id=:id AND EXISTS(SELECT 1 FROM {s}.jobs WHERE id=:job AND expires_at>clock_timestamp()) RETURNING id")), {"version": version_id, "id": lease.document_id, "job": lease.job_id})
            if published.scalar_one_or_none() is None:
                raise StaleLease("Job lease expired before publication")
            await connection.execute(text(self._sql("UPDATE {s}.versions SET state='published' WHERE id=:id")), {"id": version_id})
            if state["active_profile"] is None or state["active_embedding_profile"] is None:
                embedding = await connection.execute(text(self._sql("SELECT DISTINCT e.profile_id FROM {s}.embeddings e JOIN {s}.chunks c ON c.id=e.chunk_id WHERE c.version_id=:version")), {"version": version_id})
                await connection.execute(text(self._sql("UPDATE {s}.index_state SET active_profile=:profile,active_embedding_profile=:embedding WHERE singleton")), {"profile": profile, "embedding": embedding.scalar_one_or_none()})
            await self._bump_generation(connection)

    async def hide_document(self, document_id: str, generation: int) -> None:
        async with self.maintenance() as connection:
            result = await connection.execute(text(self._sql("UPDATE {s}.documents SET tombstone=true,active_version=NULL,generation=:generation WHERE id=:id AND generation<=:generation RETURNING id")), {"generation": generation, "id": document_id})
            if result.scalar_one_or_none() is not None:
                await connection.execute(text(self._sql("UPDATE {s}.jobs SET state='superseded',owner=NULL,expires_at=NULL WHERE document_id=:id AND state<>'done'")), {"id": document_id})
                await self._bump_generation(connection)

    def _authorization(self) -> str:
        return """JOIN {s}.sources s ON s.id=d.source_id
            JOIN {s}.grants g ON g.source_id=s.id AND g.permission='read'
            JOIN {s}.principals p ON p.id=g.principal_id
            WHERE p.id=:principal AND p.enabled AND p.expires_at>clock_timestamp()
            AND s.status='active' AND s.last_access_at>clock_timestamp()-make_interval(secs=>:ttl)
            AND NOT d.tombstone"""

    async def authorized_chunks(self, principal: Principal, source_ids: tuple[str, ...] = ()) -> tuple[StoredChunk, ...]:
        statement = "SELECT v.manifest,c.payload AS chunk,e.payload AS embedding FROM {s}.documents d JOIN {s}.versions v ON v.id=d.active_version JOIN {s}.chunks c ON c.version_id=v.id LEFT JOIN {s}.embeddings e ON e.chunk_id=c.id " + self._authorization()
        params: dict[str, object] = {"principal": principal.principal_id, "ttl": self.access_ttl}
        if source_ids:
            statement += " AND s.id=ANY(CAST(:sources AS text[]))"
            params["sources"] = list(source_ids)
        statement += " ORDER BY c.id"
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql(statement)), params)
            output: list[StoredChunk] = []
            for row in result.mappings():
                embedded: object = row["embedding"]
                output.append(StoredChunk(manifest=DocumentManifest.model_validate_json(_string(row, "manifest")), chunk=EvidenceChunk.model_validate_json(_string(row, "chunk")), embedding=Embedding.model_validate_json(embedded) if isinstance(embedded, str) else None))
            return tuple(output)

    async def read_document(self, principal: Principal, document_id: str) -> DocumentManifest | None:
        statement = "SELECT v.manifest FROM {s}.documents d JOIN {s}.versions v ON v.id=d.active_version " + self._authorization() + " AND d.id=:document"
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql(statement)), {"principal": principal.principal_id, "ttl": self.access_ttl, "document": document_id})
            value: object = result.scalar_one_or_none()
            return DocumentManifest.model_validate_json(value) if isinstance(value, str) else None

    async def read_excerpt(self, principal: Principal, document_id: str, offset: int, length: int) -> DocumentManifest | None:
        if offset < 0 or not 1 <= length <= 1000000:
            raise ValueError("Invalid read bounds")
        statement = "SELECT CAST(CAST(v.manifest AS jsonb) || jsonb_build_object('extracted_text',substring(CAST(v.manifest AS jsonb)->>'extracted_text',CAST(:offset AS integer),CAST(:length AS integer)),'summary',left(CAST(v.manifest AS jsonb)->>'summary',CAST(:length AS integer))) AS text) FROM {s}.documents d JOIN {s}.versions v ON v.id=d.active_version " + self._authorization() + " AND d.id=:document"
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql(statement)), {"principal": principal.principal_id, "ttl": self.access_ttl, "document": document_id, "offset": offset + 1, "length": length})
            value: object = result.scalar_one_or_none()
            return DocumentManifest.model_validate_json(value) if isinstance(value, str) else None

    async def excerpt_chunks(self, principal: Principal, document_id: str, version_id: str, offset: int, length: int) -> tuple[EvidenceChunk, ...]:
        if offset < 0 or not 1 <= length <= 1000000:
            raise ValueError("Invalid excerpt bounds")
        statement = "SELECT c.payload FROM {s}.documents d JOIN {s}.chunks c ON c.version_id=d.active_version " + self._authorization()
        statement += " AND d.id=:document AND c.version_id=:version AND CAST(CAST(c.payload AS jsonb)->>'normalized_start' AS bigint)<:ending AND CAST(CAST(c.payload AS jsonb)->>'normalized_end' AS bigint)>:offset ORDER BY c.ordinal LIMIT 101"
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql(statement)), {"principal": principal.principal_id, "ttl": self.access_ttl,
                "document": document_id, "version": version_id, "offset": offset, "ending": offset + length})
            return tuple(EvidenceChunk.model_validate_json(_string(row, "payload")) for row in result.mappings())

    async def search_candidates(self, principal: Principal, query: str, query_embedding: Embedding | None,
                                candidate_limit: int, source_ids: tuple[str, ...] = (), filters: SearchFilters | None = None) -> tuple[RankedCandidate, ...]:
        """Return bounded lexical and vector candidates without full document bodies."""
        if not 1 <= candidate_limit <= 1000 or len(query) > 16000:
            raise ValueError("Invalid search bounds")
        params: dict[str, object] = {"principal": principal.principal_id, "ttl": self.access_ttl,
                                    "query": query, "limit": candidate_limit}
        authorized = "SELECT c.id,c.lexical,e.vector,e.profile_id FROM {s}.documents d JOIN {s}.versions v ON v.id=d.active_version JOIN {s}.chunks c ON c.version_id=v.id LEFT JOIN {s}.embeddings e ON e.chunk_id=c.id " + self._authorization()
        if source_ids:
            authorized += " AND s.id=ANY(CAST(:sources AS text[]))"
            params["sources"] = list(source_ids)
        if filters is not None:
            for column, values, parameter in (("s.id", filters.source_ids, "filter_sources"),
                                              ("s.account_id", filters.account_ids, "accounts"),
                                              ("CAST(v.manifest AS jsonb)->>'kind'", tuple(kind.value for kind in filters.kinds), "kinds")):
                if values:
                    authorized += f" AND {column}=ANY(CAST(:{parameter} AS text[]))"
                    params[parameter] = list(values)
            if filters.observed_after is not None:
                authorized += " AND CAST(CAST(v.manifest AS jsonb)->>'observed_at' AS timestamptz)>=:after"
                params["after"] = filters.observed_after
            if filters.observed_before is not None:
                authorized += " AND CAST(CAST(v.manifest AS jsonb)->>'observed_at' AS timestamptz)<=:before"
                params["before"] = filters.observed_before
        lexical = "SELECT id,row_number() OVER(ORDER BY ts_rank_cd(lexical,plainto_tsquery('simple',:query)) DESC,id) AS lexical_rank FROM permitted WHERE lexical @@ plainto_tsquery('simple',:query) ORDER BY ts_rank_cd(lexical,plainto_tsquery('simple',:query)) DESC,id LIMIT :limit"
        vector = ""
        if query_embedding is not None:
            params["profile"] = query_embedding.profile_id
            params["vector"] = json.dumps(query_embedding.values)
            vector = ", semantic AS (SELECT id,row_number() OVER(ORDER BY vector <=> CAST(:vector AS vector),id) AS vector_rank FROM permitted WHERE profile_id=:profile ORDER BY vector <=> CAST(:vector AS vector),id LIMIT :limit)"
        selected = "SELECT id FROM lexical" + (" UNION SELECT id FROM semantic" if query_embedding is not None else "")
        statement = "WITH permitted AS (" + authorized + "), lexical AS (" + lexical + ")" + vector
        rank_column = "r.vector_rank" if query_embedding is not None else "NULL::bigint AS vector_rank"
        statement += ", selected AS (" + selected + ") SELECT CAST(CAST(v.manifest AS jsonb) || '{\"extracted_text\":\"\",\"summary\":\"\"}'::jsonb AS text) AS manifest,c.payload AS chunk,e.payload AS embedding,l.lexical_rank," + rank_column + " FROM selected t JOIN {s}.chunks c ON c.id=t.id JOIN {s}.versions v ON v.id=c.version_id LEFT JOIN {s}.embeddings e ON e.chunk_id=c.id LEFT JOIN lexical l ON l.id=t.id"
        if query_embedding is not None:
            statement += " LEFT JOIN semantic r ON r.id=t.id"
        statement += " ORDER BY c.id"
        async with self.engine.connect() as connection:
            if query_embedding is not None:
                result = await connection.execute(text(self._sql("SELECT dimensions FROM {s}.profiles WHERE id=:id")), {"id": query_embedding.profile_id})
                dimension: object = result.scalar_one_or_none()
                if dimension is not None and dimension != len(query_embedding.values):
                    raise ValueError("Query embedding dimensions differ from the profile")
            result = await connection.execute(text(self._sql(statement)), params)
            output: list[RankedCandidate] = []
            for row in result.mappings():
                embedded: object = row["embedding"]
                output.append(RankedCandidate(manifest=DocumentManifest.model_validate_json(_string(row, "manifest")), chunk=EvidenceChunk.model_validate_json(_string(row, "chunk")), embedding=Embedding.model_validate_json(embedded) if isinstance(embedded, str) else None, lexical_rank=cast(int | None, row["lexical_rank"]), vector_rank=cast(int | None, row["vector_rank"])))
            return tuple(output)

    async def source_status(self, principal: Principal) -> tuple[SourceStatus, ...]:
        statement = """SELECT s.* FROM {s}.sources s JOIN {s}.grants g ON g.source_id=s.id
            JOIN {s}.principals p ON p.id=g.principal_id WHERE p.id=:principal AND p.enabled
            AND p.expires_at>clock_timestamp() AND g.permission='read' ORDER BY s.id"""
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql(statement)), {"principal": principal.principal_id})
            return tuple(SourceStatus(source_id=_string(row, "id"), account_id=_string(row, "account_id"), status=_string(row, "status"), last_access_at=_timestamp(row, "last_access_at"), cursor=cast(str | None, row["cursor"])) for row in result.mappings())

    async def authenticate(self, token_digest: str) -> Principal | None:
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql("SELECT id FROM {s}.principals WHERE token_digest=:digest AND enabled AND expires_at>clock_timestamp()")), {"digest": token_digest})
            value: object = result.scalar_one_or_none()
            return Principal(principal_id=value) if isinstance(value, str) else None

    async def provision_principal(self, principal_id: str, token_digest: str, expires_at: datetime, *, source_ids: tuple[str, ...] | None = None) -> None:
        if not principal_id or re.fullmatch(r"[a-f0-9]{64}", token_digest) is None or expires_at.tzinfo is None:
            raise ValueError("Invalid principal")
        async with self.maintenance() as connection:
            await connection.execute(text(self._sql("INSERT INTO {s}.principals(id,token_digest,expires_at) VALUES(:id,:digest,:expiry) ON CONFLICT(id) DO UPDATE SET token_digest=:digest,expires_at=:expiry,enabled=true")), {"id": principal_id, "digest": token_digest, "expiry": expires_at})
            if source_ids is not None:
                await connection.execute(text(self._sql("DELETE FROM {s}.grants WHERE principal_id=:id")), {"id": principal_id})
                for source in set(source_ids):
                    await connection.execute(text(self._sql("INSERT INTO {s}.grants(principal_id,source_id,permission) VALUES(:id,:source,'read')")), {"id": principal_id, "source": source})
            await self._bump_generation(connection)

    async def revoke_principal(self, principal_id: str) -> None:
        async with self.maintenance() as connection:
            await connection.execute(text(self._sql("UPDATE {s}.principals SET enabled=false WHERE id=:id")), {"id": principal_id})
            await self._bump_generation(connection)

    async def grant(self, principal_id: str, source_id: str, permission: str = "read") -> None:
        if permission != "read":
            raise ValueError("Unsupported permission")
        async with self.maintenance() as connection:
            await connection.execute(text(self._sql("INSERT INTO {s}.grants(principal_id,source_id,permission) VALUES(:principal,:source,:permission) ON CONFLICT DO NOTHING")), {"principal": principal_id, "source": source_id, "permission": permission})
            await self._bump_generation(connection)

    async def set_source_access(self, source_id: str, allowed: bool) -> None:
        async with self.maintenance() as connection:
            await connection.execute(text(self._sql("UPDATE {s}.sources SET status=:status,last_access_at=clock_timestamp() WHERE id=:id")), {"id": source_id, "status": "active" if allowed else "blocked_auth"})
            await self._bump_generation(connection)

    async def set_account_access(self, account_id: str, allowed: bool) -> None:
        async with self.maintenance() as connection:
            status = "active" if allowed else "blocked_auth"
            await connection.execute(text(self._sql("UPDATE {s}.accounts SET status=:status WHERE id=:id")), {"id": account_id, "status": status})
            await connection.execute(text(self._sql("UPDATE {s}.sources SET status=:status,last_access_at=clock_timestamp() WHERE account_id=:id")), {"id": account_id, "status": status})
            await self._bump_generation(connection)

    async def index_generation(self) -> int:
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql("SELECT generation FROM {s}.index_state WHERE singleton")))
            value: object = result.scalar_one()
            if not isinstance(value, int):
                raise RepositoryError("Invalid index generation")
            return value

    async def retry_jobs(self, job_id: str | None = None) -> int:
        async with self.maintenance() as connection:
            statement = "UPDATE {s}.jobs SET state='pending',available_at=clock_timestamp(),attempts=0 WHERE state IN ('dead_letter','blocked_auth','blocked_capability')"
            parameters: dict[str, object] = {}
            if job_id is not None:
                statement += " AND id=:id"
                parameters["id"] = job_id
            result = await connection.execute(text(self._sql(statement + " RETURNING id")), parameters)
            return len(result.all())

    async def reindex(self, profile: str) -> int:
        if re.fullmatch(r"[0-9a-f]{64}", profile) is None:
            raise ValueError("Invalid processing profile")
        async with self.maintenance() as connection:
            await connection.execute(text(self._sql("UPDATE {s}.index_state SET pending_profile=:profile WHERE singleton")), {"profile": profile})
            result = await connection.execute(text(self._sql("SELECT DISTINCT ON(d.id) d.id,j.event FROM {s}.documents d JOIN {s}.jobs j ON j.document_id=d.id WHERE NOT d.tombstone AND CAST(CAST(j.event AS jsonb)->>'source_generation' AS bigint)=d.generation ORDER BY d.id,j.id")))
            count = 0
            for row in result.mappings():
                identity = _string(row, "id")
                event = SourceEvent.model_validate_json(_string(row, "event"))
                job_id = str(uuid5(NAMESPACE_URL, json.dumps(("reindex", identity, profile, event.source_generation))))
                inserted = await connection.execute(text(self._sql("INSERT INTO {s}.jobs(id,document_id,event,processing_profile) VALUES(:id,:document,:event,:profile) ON CONFLICT DO NOTHING RETURNING id")), {"id": job_id, "document": identity, "event": _string(row, "event"), "profile": profile})
                if inserted.scalar_one_or_none() is not None:
                    count += 1
            await self._activate_profile(connection, profile)
            return count

    async def _activate_profile(self, connection: AsyncConnection, profile: str, lease: JobLease | None = None) -> bool:
        missing = await connection.execute(text(self._sql("SELECT d.id FROM {s}.documents d WHERE NOT d.tombstone AND NOT EXISTS(SELECT 1 FROM {s}.versions v WHERE v.document_id=d.id AND v.profile=:profile AND v.generation=d.generation AND v.state IN ('ready','published')) LIMIT 1")), {"profile": profile})
        if missing.scalar_one_or_none() is not None:
            return False
        embeddings = await connection.execute(text(self._sql("SELECT DISTINCT e.profile_id FROM {s}.documents d JOIN {s}.versions v ON v.document_id=d.id AND v.generation=d.generation JOIN {s}.chunks c ON c.version_id=v.id JOIN {s}.embeddings e ON e.chunk_id=c.id WHERE NOT d.tombstone AND v.profile=:profile")), {"profile": profile})
        profiles = embeddings.scalars().all()
        if len(profiles) > 1:
            raise ImmutableConflict("A corpus profile has mixed embedding profiles")
        await connection.execute(text(self._sql("UPDATE {s}.documents d SET active_version=v.id FROM {s}.versions v WHERE v.document_id=d.id AND v.generation=d.generation AND v.profile=:profile AND v.state IN ('ready','published') AND NOT d.tombstone")), {"profile": profile})
        await connection.execute(text(self._sql("UPDATE {s}.versions SET state='published' WHERE profile=:profile AND state='ready'")), {"profile": profile})
        activation = "UPDATE {s}.index_state SET active_profile=:profile,active_embedding_profile=:embedding,pending_profile=NULL,generation=generation+1 WHERE singleton"
        parameters: dict[str, object] = {"profile": profile, "embedding": profiles[0] if profiles else None}
        if lease is not None:
            activation += " AND EXISTS(SELECT 1 FROM {s}.jobs WHERE id=:job AND expires_at>clock_timestamp())"
            parameters["job"] = lease.job_id
        activated = await connection.execute(text(self._sql(activation + " RETURNING generation")), parameters)
        if activated.scalar_one_or_none() is None:
            raise StaleLease("Job lease expired before corpus activation")
        return True

    async def activate_profile(self, profile: str) -> bool:
        if not profile:
            raise ValueError("Profile must be nonempty")
        async with self.maintenance() as connection:
            existing = await connection.execute(text(self._sql("SELECT id FROM {s}.versions WHERE profile=:profile LIMIT 1")), {"profile": profile})
            if existing.scalar_one_or_none() is None:
                return False
            return await self._activate_profile(connection, profile)

    async def active_embedding_profile(self) -> str | None:
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql("SELECT active_embedding_profile FROM {s}.index_state WHERE singleton")))
            value: object = result.scalar_one_or_none()
            return value if isinstance(value, str) else None

    async def job_counts(self) -> dict[str, int]:
        async with self.engine.connect() as connection:
            result = await connection.execute(text(self._sql("SELECT state,count(*) AS count FROM {s}.jobs GROUP BY state")))
            return {_string(row, "state"): _integer(row, "count") for row in result.mappings()}
