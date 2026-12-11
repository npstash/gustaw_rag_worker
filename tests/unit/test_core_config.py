"""Check strict configuration and the boundaries of the secrets."""
from __future__ import annotations

from pathlib import Path

import pytest
from maya_auth import CredentialStore, CredentialStoreError, SecretNotFoundError
from pydantic import ValidationError
from rig import ABSENT_SECRET, CREDENTIALS, SOCKET, VALUES, VAULT, configuration

from gustaw_rag_worker.config import AppConfig, CredentialsConfig, SecretConfig
from gustaw_rag_worker.credentials import Secrets


def test_configuration_with_placeholders_has_valid_schema_but_cannot_start() -> None:
    config = configuration()
    assert config.database.schema_name == "rag"
    with pytest.raises(ValueError, match="placeholder"):
        config.validate_production()


def test_unknown_fields_and_invalid_overlap_fail() -> None:
    config = configuration()
    with pytest.raises(ValidationError):
        AppConfig.model_validate_json(config.model_dump_json()[:-1] + ',"unknown":true}')
    with pytest.raises(ValidationError):
        type(config.rag).model_validate_json(config.rag.model_dump_json().replace('"chunk_overlap":64', '"chunk_overlap":512'))


def test_backup_does_not_require_application_credentials() -> None:
    config = configuration()
    backup = config.backup.model_copy(update={"enabled": True})
    storage = config.storage.model_copy(update={"primary_uuid": "primary-uuid", "primary_marker": "primary", "backup_uuid": "backup-uuid", "backup_marker": "backup"})
    credentials = CredentialsConfig(vault=VAULT, socket=SOCKET, secrets={
        name: CREDENTIALS.secrets[name] for name in (config.database.backup_password_secret, config.backup.passphrase_secret)})
    production = config.model_copy(update={"backup": backup, "storage": storage, "credentials": credentials})
    production.validate_production(role="backup")
    with pytest.raises(ValueError):
        production.validate_production(role="app")


def test_configuration_names_the_place_of_each_secret() -> None:
    config = configuration()
    for role in ("app", "backup"):
        config.validate_secrets(config.secret_names(role))
    placeholder = SecretConfig(system="REPLACE_SYSTEM", key="password", env="GUSTAW_RAG_WORKER_DATABASE_PASSWORD")
    secrets = {**config.credentials.secrets, config.database.password_secret: placeholder}
    changed = config.model_copy(update={"credentials": config.credentials.model_copy(update={"secrets": secrets})})
    with pytest.raises(ValueError, match="placeholder"):
        changed.validate_secrets(config.secret_names("app"))
    with pytest.raises(ValueError, match="missing"):
        config.validate_secrets(("absent",))


@pytest.mark.parametrize(("vault", "socket"), (("", SOCKET), (VAULT, "relative.sock"), (VAULT, "")))
def test_credentials_need_a_vault_and_an_absolute_socket(vault: str, socket: str) -> None:
    with pytest.raises(ValidationError):
        CredentialsConfig(vault=vault, socket=socket, secrets={})


def test_store_gives_the_preloaded_value_of_each_secret(store: CredentialStore) -> None:
    secrets = Secrets(store=store, credentials=CREDENTIALS)
    for name, value in VALUES.items():
        assert secrets.get_secret(name=name) == value


def test_missing_secret_raises(store: CredentialStore) -> None:
    secrets = Secrets(store=store, credentials=CREDENTIALS)
    with pytest.raises(SecretNotFoundError):
        secrets.get_secret(name=ABSENT_SECRET)
    with pytest.raises(CredentialStoreError):
        secrets.get_secret(name="not_configured")


@pytest.mark.parametrize(
    ("mode", "error"),
    (
        ("valid", None),
        ("expired_summary", "capability_expired"),
        ("missing_embedding", "capability_unverified"),
        ("wrong_embedding_dimensions", "embedding_capability_mismatch"),
        ("missing_broker_isolation", "broker_isolation_unverified"),
        ("nextcloud_without_vision", "capability_unverified"),
        ("recordings_without_audio", "capability_unverified"),
        ("changed_configuration", "capability_configuration_changed"),
    ),
)
def test_doctor_capability_evidence(tmp_path: Path, mode: str, error: str | None) -> None:
    from datetime import datetime, timedelta, timezone
    from hashlib import sha256

    from gustaw_rag_worker.models import ModelError
    from gustaw_rag_worker.runtime import Capability, CapabilityEvidence, validate_capabilities

    config = configuration()
    if mode == "nextcloud_without_vision":
        sources = config.sources.model_copy(update={"nextcloud": config.sources.nextcloud.model_copy(update={"enabled": True})})
        config = config.model_copy(update={"sources": sources})
    if mode == "recordings_without_audio":
        recordings = tuple(recording.model_copy(update={"enabled": True}) for recording in config.sources.recordings)
        config = config.model_copy(update={"sources": config.sources.model_copy(update={"recordings": recordings})})
    expires = datetime.now(timezone.utc) + timedelta(days=1)
    routes = {
        "summary": Capability(
            endpoint=config.models.broker.base_url, model=config.models.broker.agent, local=True,
            expires_at=expires - timedelta(days=2) if mode == "expired_summary" else expires,
            context_tokens=8192, tools_disabled=mode != "missing_broker_isolation",
        ),
        "embedding": Capability(
            endpoint=config.models.ollama.base_url, model=config.models.ollama.embedding_model, local=True,
            expires_at=expires, context_tokens=8192,
            dimensions=config.models.ollama.embedding_dimensions + (1 if mode == "wrong_embedding_dimensions" else 0),
        ),
    }
    if mode == "missing_embedding":
        del routes["embedding"]
    fingerprint = sha256(config.model_dump_json().encode()).hexdigest() if mode != "changed_configuration" else "stale"
    evidence = CapabilityEvidence(configuration_sha256=fingerprint, routes=routes)
    path = tmp_path / "capabilities.json"
    path.write_text(evidence.model_dump_json(), encoding="utf-8")
    if error is None:
        validate_capabilities(path, config)
    else:
        with pytest.raises(ModelError) as caught:
            validate_capabilities(path, config)
        assert caught.value.code == error
