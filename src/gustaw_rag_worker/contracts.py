"""Strict messages shared by source, worker, and retrieval components."""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class SourceKind(StrEnum):
    AUDIO = "audio"
    PHOTO = "photo"
    MAIL = "mail"
    DOCS = "docs"


class OriginalReference(Record):
    kind: SourceKind
    account_id: str
    native_id: str
    display_name: str
    uri_or_path: str
    availability: Literal["available", "unavailable", "deleted", "denied"] = "available"


class TextLocator(Record):
    kind: Literal["text"] = "text"
    start: int = Field(default=0, ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def ordered(self) -> TextLocator:
        if self.end < self.start:
            raise ValueError("Invalid character range")
        return self


class AudioLocator(Record):
    kind: Literal["audio"] = "audio"
    start_seconds: float = Field(ge=0, allow_inf_nan=False)
    end_seconds: float = Field(ge=0, allow_inf_nan=False)
    speaker_label: str
    part_id: str

    @model_validator(mode="after")
    def ordered(self) -> AudioLocator:
        if self.end_seconds < self.start_seconds:
            raise ValueError("Invalid time range")
        return self


class DocsLocator(Record):
    kind: Literal["docs"] = "docs"
    tab_id: str
    start_index: int = Field(ge=0)
    end_index: int = Field(ge=0)
    heading_path: tuple[str, ...] = ()
    segment_kind: Literal["body", "header", "footer", "footnote"] = "body"
    segment_id: str = ""

    @model_validator(mode="after")
    def ordered(self) -> DocsLocator:
        if self.end_index < self.start_index:
            raise ValueError("Invalid document index range")
        return self


class MailLocator(Record):
    kind: Literal["mail"] = "mail"
    body_part_id: str
    start: int = Field(ge=0)
    end: int = Field(ge=0)


class PhotoLocator(Record):
    kind: Literal["photo"] = "photo"
    image_id: str
    region: tuple[float, float, float, float] | None = None


EvidenceLocator = Annotated[TextLocator | AudioLocator | DocsLocator | MailLocator | PhotoLocator, Field(discriminator="kind")]


class SourceEvent(Record):
    source_id: str
    event_key: str
    native_id: str
    action: Literal["upsert", "delete", "deny"]
    revision: str
    observed_at: datetime
    source_generation: int = Field(ge=1)
    account_id: str
    kind: SourceKind
    original_reference: OriginalReference

    @field_validator("observed_at")
    @classmethod
    def aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("Timestamp requires an offset")
        return value


class SourcePage(Record):
    source_id: str
    account_id: str
    events: tuple[SourceEvent, ...]
    expected_cursor: str | None
    next_cursor: str | None
    complete: bool = False

    @model_validator(mode="after")
    def matching_source(self) -> SourcePage:
        if len({event.event_key for event in self.events}) != len(self.events):
            raise ValueError("Duplicate event keys")
        for event in self.events:
            if event.source_id != self.source_id or event.account_id != self.account_id:
                raise ValueError("Event belongs to another source")
        return self


class DocumentManifest(Record):
    document_id: str
    version_id: str
    account_id: str
    source_id: str
    kind: SourceKind
    original_reference: OriginalReference
    artifact_hashes: tuple[str, ...]
    processing_profile: str
    source_revision: str
    source_generation: int = Field(ge=1)
    extracted_text: str
    summary: str = ""
    warnings: tuple[str, ...] = ()
    observed_at: datetime | None = None


class EvidenceChunk(Record):
    chunk_id: str
    version_id: str
    ordinal: int = Field(ge=0)
    text: str
    locator: EvidenceLocator
    extraction_kind: Literal["source", "summary", "visual_description"] = "source"
    warnings: tuple[str, ...] = ()
    token_count: int = Field(default=0, ge=0)
    normalized_start: int | None = Field(default=None, ge=0)
    normalized_end: int | None = Field(default=None, ge=0)


class Embedding(Record):
    chunk_id: str
    profile_id: str
    values: tuple[float, ...]

    @field_validator("values")
    @classmethod
    def finite(cls, values: tuple[float, ...]) -> tuple[float, ...]:
        from math import isfinite
        if not values or not all(isfinite(value) for value in values):
            raise ValueError("Invalid embedding")
        return values


class Summary(Record):
    text: str
    language: str
    evidence_chunk_ids: tuple[str, ...]
    uncertainties: tuple[str, ...]
    model_profile: str
    prompt_hash: str


class TranscriptTurn(Record):
    speaker_label: str
    start_seconds: float = Field(ge=0, allow_inf_nan=False)
    end_seconds: float = Field(ge=0, allow_inf_nan=False)
    text: str
    part_id: str
    speaker_alignment_status: Literal["unaligned", "aligned", "unavailable"]

    @model_validator(mode="after")
    def ordered(self) -> TranscriptTurn:
        if self.end_seconds < self.start_seconds:
            raise ValueError("Invalid transcript time range")
        return self


class PhotoDescription(Record):
    observed_objects: tuple[str, ...]
    visible_text: str
    description: str
    uncertain_inferences: tuple[str, ...]
    model_profile: str


class Principal(Record):
    principal_id: str


class JobLease(Record):
    job_id: str
    document_id: str
    event: SourceEvent
    owner: str
    fencing_token: int
    attempts: int
    expires_at: datetime
    processing_profile: str | None = None


class SearchResult(Record):
    document_id: str
    version_id: str
    chunk_id: str
    excerpt: str
    score: float = Field(allow_inf_nan=False)
    original_reference: OriginalReference
    locator: EvidenceLocator
    warnings: tuple[str, ...] = ()


class StoredChunk(Record):
    manifest: DocumentManifest
    chunk: EvidenceChunk
    embedding: Embedding | None = None


class RankedCandidate(StoredChunk):
    lexical_rank: int | None = Field(default=None, ge=1)
    vector_rank: int | None = Field(default=None, ge=1)


class SourceStatus(Record):
    source_id: str
    account_id: str
    status: str
    last_access_at: datetime | None
    cursor: str | None


class BackupSnapshot(Record):
    snapshot_id: str
    artifact_hashes: tuple[str, ...]
    index_generation: int


class SearchFilters(Record):
    source_ids: tuple[str, ...] = ()
    account_ids: tuple[str, ...] = ()
    kinds: tuple[SourceKind, ...] = ()
    observed_after: datetime | None = None
    observed_before: datetime | None = None

    @model_validator(mode="after")
    def dates(self) -> SearchFilters:
        for value in (self.observed_after, self.observed_before):
            if value is not None and value.tzinfo is None:
                raise ValueError("Date filters require an offset")
        if self.observed_after is not None and self.observed_before is not None and self.observed_after > self.observed_before:
            raise ValueError("Date filters are reversed")
        if max(len(self.source_ids), len(self.account_ids), len(self.kinds)) > 100:
            raise ValueError("Too many filters")
        return self
