"""Validate public configuration before a component reads secrets."""
from __future__ import annotations

import ipaddress
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from gustaw_rag_worker.contracts import Record


class DeploymentConfig(Record):
    lan_ip: str
    lan_cidr: str
    mcp_port: int = Field(ge=1, le=65535)
    source_repository: str
    source_revision: str


class StorageConfig(Record):
    host_primary_root: str
    host_recordings_root: str
    host_backup_root: str
    data_root: str
    recordings_root: str
    backup_root: str
    primary_uuid: str
    backup_uuid: str
    primary_marker: str
    backup_marker: str
    minimum_free_bytes: int = Field(ge=1)

    @model_validator(mode="after")
    def paths(self) -> StorageConfig:
        for path in (self.host_primary_root, self.host_recordings_root, self.host_backup_root,
                     self.data_root, self.recordings_root, self.backup_root):
            validate_absolute_path(path)
        if self.host_primary_root == self.host_backup_root or self.data_root == self.backup_root:
            raise ValueError("Primary and backup roots must differ")
        return self


class SecretConfig(Record):
    """The place of one secret: the vault entry and its key, and the environment variable."""

    entry: str | None = None
    key: str | None = None
    env: str | None = None


class CredentialsConfig(Record):
    """The section `credentials` of secrets_proxy. An empty vault selects the environment."""

    vault: str
    secrets: dict[str, SecretConfig]

    def section(self, names: Iterable[str]) -> dict[str, object]:
        """The section for secrets_proxy.open_secrets with only the secrets `names`."""
        selected: dict[str, object] = {}
        for name in names:
            secret = self.secrets.get(name)
            if secret is None:
                raise ValueError("Required secret is missing")
            selected[name] = secret.model_dump(exclude_none=True)
        return {"vault": self.vault, "secrets": selected}


class DatabaseConfig(Record):
    host: str
    port: int = Field(ge=1, le=65535)
    name: str
    schema_name: str = Field(alias="schema")
    app_user: str
    backup_user: str
    password_secret: str
    backup_password_secret: str
    tables: tuple[str, ...]

    @model_validator(mode="after")
    def identifiers(self) -> DatabaseConfig:
        for value in (self.schema_name, self.name, self.app_user, self.backup_user, *self.tables):
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", value):
                raise ValueError("Invalid database identifier")
        return self


class GrantConfig(Record):
    principal_id: str
    source_id: str
    permission: Literal["read"] = "read"


class McpConfig(Record):
    listen_host: str
    port: int = Field(ge=1, le=65535)
    path: Literal["/mcp"]
    protocol: str
    public_url: str
    allowed_hosts: tuple[str, ...]
    allowed_origins: tuple[str, ...]
    tls_certificate: str
    tls_private_key_secret: str
    authentication: Literal["provisioned_bearer"]
    request_bytes: int = Field(ge=1)
    requests_per_minute_per_principal: int = Field(ge=1)
    read_max_characters: int = Field(ge=1, le=999999)
    token_ttl_days: int = Field(ge=1)
    grants: tuple[GrantConfig, ...]
    request_timeout_seconds: int = Field(default=60, ge=1)
    concurrent_requests_per_principal: int = Field(default=2, ge=1)


class RagConfig(Record):
    backend: Literal["embedded_postgres"]
    internal_bind: str
    chunk_tokens: int = Field(ge=1)
    chunk_overlap: int = Field(ge=0)
    search_default_limit: int = Field(ge=1)
    search_max_limit: int = Field(ge=1)
    candidate_limit: int = Field(ge=1, le=1000)
    rrf_k: int = Field(ge=1)
    lexical_configuration: Literal["simple"]
    cursor_key_secret: str

    @model_validator(mode="after")
    def bounds(self) -> RagConfig:
        if self.chunk_overlap >= self.chunk_tokens:
            raise ValueError("Chunk overlap must be below chunk size")
        if self.search_default_limit > self.search_max_limit or self.search_max_limit > self.candidate_limit:
            raise ValueError("Invalid search limits")
        host, separator, port = self.internal_bind.rpartition(":")
        if not separator or host != "127.0.0.1" or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError("Internal RAG must bind to IPv4 loopback")
        return self


class WorkerConfig(Record):
    poll_seconds: int = Field(ge=1)
    reconcile_seconds: int = Field(ge=1)
    file_stable_seconds: int = Field(ge=1)
    missing_complete_scans: int = Field(ge=2)
    source_access_ttl_seconds: int = Field(ge=1)
    concurrency: int = Field(ge=1)
    model_concurrency: int = Field(ge=1)
    attempts: int = Field(ge=1)
    backoff_initial_seconds: int = Field(ge=1)
    backoff_max_seconds: int = Field(ge=1)
    lease_seconds: int = Field(ge=1)
    lease_renew_seconds: int = Field(ge=1)
    http_timeout_seconds: int = Field(ge=1)
    model_timeout_seconds: int = Field(ge=1)
    audio_timeout_seconds: int = Field(ge=1)
    queue_high_water: int = Field(ge=1)
    source_max_bytes: int = Field(ge=1, le=67108864)
    image_max_pixels: int = Field(ge=1)
    audit_retention_days: int = Field(ge=1)
    obsolete_version_retention_days: int = Field(ge=1)

    @model_validator(mode="after")
    def bounds(self) -> WorkerConfig:
        if self.lease_renew_seconds >= self.lease_seconds:
            raise ValueError("Lease renewal must precede expiry")
        if self.backoff_initial_seconds > self.backoff_max_seconds:
            raise ValueError("Invalid backoff bounds")
        return self


class RecordingConfig(Record):
    id: str
    enabled: bool
    root: str
    extensions: tuple[str, ...]


class NextcloudConfig(Record):
    enabled: bool
    base_url: str
    webdav_root: str
    folders: tuple[str, ...]
    username_secret: str
    app_password_secret: str
    extensions: tuple[str, ...]


class GoogleAccountConfig(Record):
    id: str
    email: str
    client_id_secret: str
    client_secret_secret: str
    refresh_token_secret: str
    gmail_enabled: bool
    docs_enabled: bool
    gmail_query: str
    drive_folders: tuple[str, ...]
    shared_drive_ids: tuple[str, ...]


class GoogleConfig(Record):
    oauth_authorize_url: str
    oauth_token_url: str
    gmail_base_url: str
    drive_base_url: str
    docs_base_url: str
    cloud_project_id: str
    accounts: tuple[GoogleAccountConfig, ...]
    scopes: tuple[str, ...]


class SourcesConfig(Record):
    recordings: tuple[RecordingConfig, ...]
    nextcloud: NextcloudConfig
    google: GoogleConfig


class BrokerConfig(Record):
    base_url: str
    agent: str
    client: str
    workspace: str
    username_secret: str
    password_secret: str
    ca_file: str


class OpenCodeConfig(Record):
    enabled: bool
    base_url: str
    api_profile: str
    username_secret: str
    password_secret: str


class LmStudioConfig(Record):
    base_url: str
    summary_model: str
    vision_model: str
    api_key_secret: str


class OllamaConfig(Record):
    base_url: str
    summary_model: str
    embedding_model: str
    embedding_digest: str
    embedding_dimensions: int = Field(ge=1, le=16000)
    api_key_secret: str | None


class CloudflareConfig(Record):
    enabled: bool
    route_owner: Literal["opencode"]
    account_id: str
    model: str
    daily_request_cap: int = Field(ge=0)


class ClaudeConfig(Record):
    enabled: bool
    route_owner: Literal["broker"]
    agent: str
    daily_request_cap: int = Field(ge=0)


class ModelsConfig(Record):
    cloud_allowed: bool
    summary_route: Literal["broker_local", "ollama", "lm_studio", "opencode", "cloudflare", "claude"]
    summary_output_tokens: int = Field(ge=1)
    broker: BrokerConfig
    opencode: OpenCodeConfig
    lm_studio: LmStudioConfig
    ollama: OllamaConfig
    cloudflare: CloudflareConfig
    claude: ClaudeConfig

    @model_validator(mode="after")
    def cloud_policy(self) -> ModelsConfig:
        if not self.cloud_allowed and (self.cloudflare.enabled or self.claude.enabled or self.summary_route in ("cloudflare", "claude")):
            raise ValueError("Cloud routes require explicit policy permission")
        if self.cloudflare.enabled and self.cloudflare.daily_request_cap == 0:
            raise ValueError("Cloud route requires a positive request cap")
        if self.claude.enabled and self.claude.daily_request_cap == 0:
            raise ValueError("Cloud route requires a positive request cap")
        return self


class AudioConfig(Record):
    base_url: str
    profile: Literal["gustaw_extended", "openai"]
    model: str
    api_key_secret: str | None
    part_max_bytes: int = Field(ge=1)
    overlap_seconds: int = Field(ge=0)
    allow_incomplete_diarization: bool


class BackupConfig(Record):
    enabled: bool
    repository: str
    passphrase_secret: str
    encryption: Literal["repokey-blake2"]
    interval_seconds: int = Field(ge=1)
    keep_daily: int = Field(ge=1)
    keep_weekly: int = Field(ge=1)
    keep_monthly: int = Field(ge=1)
    check_interval_days: int = Field(ge=1)
    restore_drill_days: int = Field(ge=1)
    archive_prefix: str
    staging_root: str


class AppConfig(Record):
    schema_version: Literal[1]
    example_only: bool
    system_name: Literal["gustaw_rag_worker"]
    deployment: DeploymentConfig
    storage: StorageConfig
    credentials: CredentialsConfig
    database: DatabaseConfig
    mcp: McpConfig
    rag: RagConfig
    worker: WorkerConfig
    sources: SourcesConfig
    models: ModelsConfig
    audio: AudioConfig
    backup: BackupConfig

    @model_validator(mode="after")
    def identities(self) -> AppConfig:
        source_ids = [source.id for source in self.sources.recordings]
        account_ids = [account.id for account in self.sources.google.accounts]
        for ids in (source_ids, account_ids):
            if len(ids) != len(set(ids)) or not all(ids):
                raise ValueError("Duplicate or empty configured identity")
        for source in self.sources.recordings:
            validate_absolute_path(source.root)
        return self

    def secret_names(self, role: Literal["app", "backup"] = "app") -> tuple[str, ...]:
        """The names of the secrets that the processes of `role` read at their start."""
        if role == "backup":
            return (self.backup.passphrase_secret, self.database.backup_password_secret)
        names: list[str | None] = [self.database.password_secret, self.mcp.tls_private_key_secret,
                                   self.rag.cursor_key_secret, self.models.ollama.api_key_secret]
        route = self.models.summary_route
        if route in ("broker_local", "claude"):
            names.extend((self.models.broker.username_secret, self.models.broker.password_secret))
        elif route == "lm_studio":
            names.append(self.models.lm_studio.api_key_secret)
        elif route in ("opencode", "cloudflare"):
            names.extend((self.models.opencode.username_secret, self.models.opencode.password_secret))
        if any(recording.enabled for recording in self.sources.recordings):
            names.append(self.audio.api_key_secret)
        if self.sources.nextcloud.enabled:
            names.extend((self.sources.nextcloud.username_secret, self.sources.nextcloud.app_password_secret,
                          self.models.lm_studio.api_key_secret))
        for account in self.sources.google.accounts:
            if account.gmail_enabled or account.docs_enabled:
                names.extend((account.client_id_secret, account.client_secret_secret, account.refresh_token_secret))
        return tuple(dict.fromkeys(name for name in names if name is not None))

    def validate_secrets(self, names: Iterable[str]) -> None:
        """Check that the configuration gives the place of each secret for the selected provider."""
        for name in names:
            secret = self.credentials.secrets.get(name)
            if secret is None:
                raise ValueError("Required secret is missing")
            if self.credentials.vault:
                if secret.entry is None or secret.key is None:
                    raise ValueError("A secret in a vault requires an entry and a key")
                reject_placeholder(secret.entry)
            elif secret.env is None:
                raise ValueError("A secret without a vault requires an environment variable")

    def validate_production(self, role: Literal["app", "backup"] = "app") -> None:
        if self.example_only:
            raise ValueError("Example configuration cannot start a production role")
        common_values = (self.database.host, self.database.name, self.storage.primary_uuid,
                         self.storage.primary_marker, self.storage.host_primary_root, self.storage.data_root)
        for value in common_values:
            reject_placeholder(value)
        if role == "backup":
            self._validate_backup()
            return
        required: list[str] = [self.storage.primary_uuid, self.storage.primary_marker,
                               self.mcp.public_url, *self.mcp.allowed_hosts,
                               self.models.ollama.base_url, self.models.ollama.embedding_model,
                               self.models.ollama.embedding_digest, self.mcp.tls_certificate,
                               self.database.app_user]
        if self.models.summary_route == "broker_local":
            required.extend((self.models.broker.base_url, self.models.broker.agent, self.models.broker.workspace))
        elif self.models.summary_route == "ollama":
            required.append(self.models.ollama.summary_model)
        elif self.models.summary_route == "lm_studio":
            required.extend((self.models.lm_studio.base_url, self.models.lm_studio.summary_model))
        elif self.models.summary_route == "opencode":
            if not self.models.opencode.enabled:
                raise ValueError("Selected route is disabled")
            required.extend((self.models.opencode.base_url, self.models.opencode.api_profile))
        elif self.models.summary_route == "cloudflare":
            if not self.models.cloudflare.enabled:
                raise ValueError("Selected route is disabled")
            required.extend((self.models.cloudflare.account_id, self.models.cloudflare.model))
        elif self.models.summary_route == "claude":
            if not self.models.claude.enabled:
                raise ValueError("Selected route is disabled")
            required.append(self.models.claude.agent)
        for recording in self.sources.recordings:
            if recording.enabled:
                required.extend((self.audio.base_url, self.audio.model, recording.root))
        if self.sources.nextcloud.enabled:
            required.extend((self.sources.nextcloud.base_url, self.models.lm_studio.base_url,
                             self.models.lm_studio.vision_model))
        for account in self.sources.google.accounts:
            if account.gmail_enabled or account.docs_enabled:
                required.extend((account.id, account.email, self.sources.google.cloud_project_id))
                required.extend((self.sources.google.oauth_authorize_url, self.sources.google.oauth_token_url,
                                 self.sources.google.gmail_base_url, self.sources.google.drive_base_url,
                                 self.sources.google.docs_base_url))
        if self.backup.enabled:
            if self.storage.primary_uuid == self.storage.backup_uuid:
                raise ValueError("Primary and backup disks must differ")
        self.validate_secrets(self.secret_names("app"))
        if not self.mcp.allowed_hosts:
            raise ValueError("MCP requires an explicit host allowlist")
        if urlsplit(self.mcp.public_url).scheme != "https":
            raise ValueError("MCP requires HTTPS")
        for value in required:
            reject_placeholder(value)
            if "://" in value:
                validate_http_url(value)
        address = ipaddress.ip_address(self.deployment.lan_ip)
        if address not in ipaddress.ip_network(self.deployment.lan_cidr):
            raise ValueError("LAN address lies outside the configured network")
        reject_placeholder(self.deployment.lan_ip)

    def _validate_backup(self) -> None:
        if not self.backup.enabled:
            raise ValueError("Backup role is disabled")
        if self.storage.primary_uuid == self.storage.backup_uuid:
            raise ValueError("Primary and backup disks must differ")
        for value in (self.storage.backup_uuid, self.storage.backup_marker, self.storage.host_backup_root,
                      self.backup.repository, self.backup.staging_root, self.database.backup_user):
            reject_placeholder(value)
        validate_absolute_path(self.backup.repository)
        validate_absolute_path(self.backup.staging_root)
        self.validate_secrets(self.secret_names("backup"))


def validate_absolute_path(value: str) -> None:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or "\x00" in value:
        raise ValueError("Path must be absolute and normalized")


def reject_placeholder(value: str) -> None:
    lowered = value.lower()
    if not value.strip() or any(marker in lowered for marker in ("replace_", "dummy", "example.invalid", "example-", "-example")):
        raise ValueError("Required value contains a placeholder")
    host = urlsplit(value).hostname if "://" in value else value
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return
    documentation_ranges = ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")
    if any(address in ipaddress.ip_network(network) for network in documentation_ranges):
        raise ValueError("Required address is reserved for documentation")


def validate_http_url(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ValueError("Invalid dependency URL")


def load_config(path: Path, *, production: bool = True, role: Literal["app", "backup"] = "app") -> AppConfig:
    config = AppConfig.model_validate_json(path.read_text(encoding="utf-8"))
    if production:
        config.validate_production(role)
    return config
