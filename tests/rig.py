"""The test configuration and the values of the fake credential store.

The configuration holds placeholders, so it cannot start a production role. A test changes the values
that it needs. The vault name and the system name are invented.
"""
from __future__ import annotations

import json
from pathlib import Path

from maya_auth import FakeSecret

from gustaw_rag_worker.config import AppConfig, CredentialsConfig, SecretConfig

VAULT: str = "vault-example"
SOCKET: str = "/run/example/auth.sock"
SYSTEM: str = "Example RAG Worker 01"
SECRET: str = "fixture-private-no-authority"
TOKEN: str = "fixture-token-with-no-authority-0123456789abcdef"
# A configured secret whose value is too short for an MCP token.
SHORT_TOKEN_SECRET: str = "mcp_short_token"
# A configured secret that the fake store does not hold.
ABSENT_SECRET: str = "absent_secret"
# The value of each configured secret. The key of the secret in the vault is its name.
VALUES: dict[str, str] = {name: SECRET for name in (
    "database_password", "database_backup_password", "database_admin_password", "restore_target_password",
    "mcp_tls_private_key", "cursor_signing_key", "nextcloud_username", "nextcloud_app_password",
    "google_personal_client_id", "google_personal_client_secret", "google_personal_refresh_token",
    "broker_username", "broker_password", "opencode_username", "opencode_password", "lm_studio_api_key",
    "ollama_api_key", "audio_api_key", "borg_passphrase")} | {"mcp_reader_token": TOKEN, SHORT_TOKEN_SECRET: "short"}
FAKE_SECRETS: list[FakeSecret] = [FakeSecret(vault=VAULT, system=SYSTEM, key=name, value=value)
                                  for name, value in VALUES.items()]
CREDENTIALS: CredentialsConfig = CredentialsConfig(vault=VAULT, socket=SOCKET, secrets={
    name: SecretConfig(system=SYSTEM, key=name, env="GUSTAW_RAG_WORKER_" + name.upper())
    for name in (*VALUES, ABSENT_SECRET)})


def config_data() -> dict[str, object]:
    """The test configuration as JSON data."""
    return {
        "schema_version": 1,
        "system_name": "gustaw_rag_worker",
        "deployment": {"lan_ip": "192.0.2.15", "lan_cidr": "192.0.2.0/24", "mcp_port": 8443,
                       "source_repository": "https://example.invalid/gustaw_rag_worker.git",
                       "source_revision": "REPLACE_WITH_IMMUTABLE_COMMIT"},
        "storage": {"host_primary_root": "/srv/rag-data", "host_recordings_root": "/srv/phone-recordings",
                    "host_backup_root": "/srv/rag-backup", "data_root": "/data", "recordings_root": "/sources/recordings",
                    "backup_root": "/backup", "primary_uuid": "REPLACE_PRIMARY_UUID", "backup_uuid": "REPLACE_BACKUP_UUID",
                    "primary_marker": "REPLACE_PRIMARY_MARKER", "backup_marker": "REPLACE_BACKUP_MARKER",
                    "minimum_free_bytes": 10737418240},
        "credentials": json.loads(CREDENTIALS.model_dump_json()),
        "database": {"host": "db", "port": 5432, "name": "gustaw_rag_worker", "schema": "rag", "app_user": "rag_app",
                     "backup_user": "rag_backup", "password_secret": "database_password",
                     "backup_password_secret": "database_backup_password",
                     "tables": ["accounts", "sources", "documents", "versions", "chunks", "embeddings", "jobs", "events",
                                "principals", "grants", "profiles", "backups", "audit"]},
        "mcp": {"listen_host": "0.0.0.0", "port": 8443, "path": "/mcp", "protocol": "2025-11-25",
                "public_url": "https://gustaw-rag-worker.example.invalid:8443/mcp",
                "allowed_hosts": ["gustaw-rag-worker.example.invalid"], "allowed_origins": [],
                "tls_certificate": "/run/config/server.crt", "tls_private_key_secret": "mcp_tls_private_key",
                "authentication": "provisioned_bearer", "request_bytes": 1048576, "requests_per_minute_per_principal": 60,
                "request_timeout_seconds": 60, "concurrent_requests_per_principal": 2, "read_max_characters": 16000,
                "token_ttl_days": 90, "grants": []},
        "rag": {"backend": "embedded_postgres", "internal_bind": "127.0.0.1:8081", "chunk_tokens": 512, "chunk_overlap": 64,
                "search_default_limit": 10, "search_max_limit": 50, "candidate_limit": 100, "rrf_k": 60,
                "lexical_configuration": "simple", "cursor_key_secret": "cursor_signing_key"},
        "worker": {"poll_seconds": 300, "reconcile_seconds": 86400, "file_stable_seconds": 60, "missing_complete_scans": 2,
                   "source_access_ttl_seconds": 86400, "concurrency": 2, "model_concurrency": 1, "attempts": 6,
                   "backoff_initial_seconds": 5, "backoff_max_seconds": 900, "lease_seconds": 120,
                   "lease_renew_seconds": 30, "http_timeout_seconds": 60, "model_timeout_seconds": 600,
                   "audio_timeout_seconds": 14400, "queue_high_water": 10000, "source_max_bytes": 33554432,
                   "image_max_pixels": 40000000, "audit_retention_days": 30, "obsolete_version_retention_days": 7},
        "sources": {
            "recordings": [{"id": "phone-main", "enabled": False, "root": "/sources/recordings",
                            "extensions": ["wav", "mp3", "m4a", "ogg", "flac"]}],
            "nextcloud": {"enabled": False, "base_url": "https://nextcloud.example.invalid",
                          "webdav_root": "/remote.php/dav/files/user", "folders": ["/Photos"],
                          "username_secret": "nextcloud_username", "app_password_secret": "nextcloud_app_password",
                          "extensions": ["jpg", "jpeg", "png", "webp", "heic"]},
            "google": {"oauth_authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
                       "oauth_token_url": "https://oauth2.googleapis.com/token",
                       "gmail_base_url": "https://gmail.googleapis.com/gmail/v1",
                       "drive_base_url": "https://www.googleapis.com/drive/v3",
                       "docs_base_url": "https://docs.googleapis.com/v1", "cloud_project_id": "REPLACE_PROJECT",
                       "accounts": [{"id": "personal", "email": "person@example.invalid",
                                     "client_id_secret": "google_personal_client_id",
                                     "client_secret_secret": "google_personal_client_secret",
                                     "refresh_token_secret": "google_personal_refresh_token", "gmail_enabled": False,
                                     "docs_enabled": False, "gmail_query": "-in:trash -in:spam", "drive_folders": [],
                                     "shared_drive_ids": []}],
                       "scopes": ["https://www.googleapis.com/auth/gmail.readonly",
                                  "https://www.googleapis.com/auth/drive.metadata.readonly",
                                  "https://www.googleapis.com/auth/documents.readonly"]}},
        "models": {
            "cloud_allowed": False, "summary_route": "broker_local", "summary_output_tokens": 512,
            "broker": {"base_url": "https://host.docker.internal:38443", "agent": "rag-local", "client": "gustaw_rag_worker",
                       "workspace": "gustaw-rag-worker-isolated", "username_secret": "broker_username",
                       "password_secret": "broker_password", "ca_file": "/run/config/broker-ca.crt"},
            "opencode": {"enabled": False, "base_url": "http://host.docker.internal:4096",
                         "api_profile": "REPLACE_VERIFIED_PROFILE", "username_secret": "opencode_username",
                         "password_secret": "opencode_password"},
            "lm_studio": {"base_url": "http://192.0.2.18:1234/v1", "summary_model": "REPLACE_LOCAL_MODEL",
                          "vision_model": "REPLACE_VISION_MODEL", "api_key_secret": "lm_studio_api_key"},
            "ollama": {"base_url": "http://host.docker.internal:11434", "summary_model": "REPLACE_SMALL_MODEL",
                       "embedding_model": "embeddinggemma", "embedding_digest": "REPLACE_VERIFIED_MODEL_DIGEST",
                       "embedding_dimensions": 768, "api_key_secret": None},
            "cloudflare": {"enabled": False, "route_owner": "opencode", "account_id": "REPLACE_ACCOUNT",
                           "model": "REPLACE_MODEL", "daily_request_cap": 0},
            "claude": {"enabled": False, "route_owner": "broker", "agent": "claude", "daily_request_cap": 0}},
        "audio": {"base_url": "http://host.docker.internal:38445", "profile": "gustaw_extended", "model": "auto",
                  "api_key_secret": None, "part_max_bytes": 24000000, "overlap_seconds": 2,
                  "allow_incomplete_diarization": False},
        "backup": {"enabled": False, "repository": "/backup/borg/gustaw_rag_worker", "passphrase_secret": "borg_passphrase",
                   "encryption": "repokey-blake2", "interval_seconds": 86400, "keep_daily": 7, "keep_weekly": 4,
                   "keep_monthly": 6, "check_interval_days": 7, "restore_drill_days": 30,
                   "archive_prefix": "gustaw_rag_worker-", "staging_root": "/backup-staging"},
    }


def write_config(path: Path) -> Path:
    """Write the test configuration to `path` as JSON."""
    path.write_text(json.dumps(config_data()), encoding="utf-8")
    return path


def configuration() -> AppConfig:
    """The test configuration."""
    return AppConfig.model_validate_json(json.dumps(config_data()))
