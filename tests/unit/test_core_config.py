"""Check strict public configuration and credential boundaries."""
from __future__ import annotations

import json
from pathlib import Path
from collections.abc import Mapping

import pytest
from pydantic import ValidationError

from gustaw_rag_worker.config import AppConfig, CredentialReference, load_config
from gustaw_rag_worker.credentials import ConfigCredentialProvider, CredentialError, VaultCredentialProvider

EXAMPLE: Path = Path(__file__).resolve().parents[5] / "local/configs/gustaw_rag_worker/config.example.json"


def test_example_has_valid_schema_but_cannot_start() -> None:
    config = load_config(EXAMPLE, production=False)
    assert config.database.schema_name == "rag"
    with pytest.raises(ValueError, match="Example"):
        config.validate_production()


def test_unknown_fields_and_invalid_overlap_fail() -> None:
    config = load_config(EXAMPLE, production=False)
    with pytest.raises(ValidationError):
        AppConfig.model_validate_json(config.model_dump_json()[:-1] + ',"unknown":true}')
    with pytest.raises(ValidationError):
        type(config.rag).model_validate_json(config.rag.model_dump_json().replace('"chunk_overlap":64', '"chunk_overlap":512'))


def test_backup_does_not_require_application_credentials() -> None:
    config = load_config(EXAMPLE, production=False)
    backup = config.backup.model_copy(update={"enabled": True})
    storage = config.storage.model_copy(update={"primary_uuid": "primary-uuid", "primary_marker": "primary", "backup_uuid": "backup-uuid", "backup_marker": "backup"})
    credentials = config.credentials.model_copy(update={"provider": "config", "references": {
        "database_backup": CredentialReference(system="backup-db", fields=("password",)),
        "borg": CredentialReference(system="backup-borg", fields=("passphrase",)),
    }})
    production = config.model_copy(update={"example_only": False, "backup": backup, "storage": storage, "credentials": credentials})
    production.validate_production(role="backup")
    with pytest.raises(ValueError):
        production.validate_production(role="app")


@pytest.mark.parametrize("provider_kind", ("config", "vault"))
def test_credential_provider_contract(provider_kind: str, tmp_path: Path) -> None:
    references = {"service": CredentialReference(system="test-service", fields=("password",))}
    values: dict[str, str] = {"password": "fixture-value-with-no-authority"}
    path = tmp_path / "credentials.json"
    path.write_text(json.dumps({"service": values}))
    path.chmod(0o600)

    def loader(system: str, vault_home: Path) -> Mapping[str, str]:
        assert system == "test-service"
        assert vault_home == tmp_path
        return values

    provider = ConfigCredentialProvider(path, references) if provider_kind == "config" else VaultCredentialProvider(tmp_path, references, loader)
    bundle = provider.resolve("service")
    assert bundle.get("password") == values["password"]
    assert values["password"] not in repr(bundle)
    with pytest.raises(CredentialError, match="missing"):
        provider.resolve("absent")
    values["password"] = "DUMMY_DO_NOT_USE"
    path.write_text(json.dumps({"service": values}))
    with pytest.raises(CredentialError, match="invalid"):
        provider.resolve("service")


def test_config_credentials_reject_public_permissions_and_symlinks(tmp_path: Path) -> None:
    path = tmp_path / "credentials.json"
    path.write_text('{"service":{"password":"fixture-value"}}')
    path.chmod(0o644)
    refs = {"service": CredentialReference(system="test-service", fields=("password",))}
    with pytest.raises(CredentialError, match="invalid"):
        ConfigCredentialProvider(path, refs).resolve("service")
    path.chmod(0o600)
    linked = tmp_path / "linked.json"
    linked.symlink_to(path)
    with pytest.raises(CredentialError):
        ConfigCredentialProvider(linked, refs).resolve("service")


def test_vault_revision_changes_on_rotation(tmp_path: Path) -> None:
    values: dict[str, str] = {"password": "fixture-first"}

    def loader(system: str, vault_home: Path) -> Mapping[str, str]:
        return values

    provider = VaultCredentialProvider(tmp_path, {"service": CredentialReference(system="test", fields=("password",))}, loader)
    first = provider.resolve("service").provider_revision
    assert provider.resolve("service").provider_revision == first
    values["password"] = "fixture-second"
    assert provider.resolve("service").provider_revision != first


def test_vault_adapter_uses_verified_credstore_fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib
    import sys
    from typing import Protocol, cast
    from gustaw_rag_worker.dependencies import find

    class FakeStore(Protocol):
        def set_system(self, system: str, *, secrets: dict[str, str]) -> object: ...

    class FakeFactory(Protocol):
        def __call__(self, home: Path) -> FakeStore: ...

    project = Path(__file__).resolve().parents[2]
    dependency = find("maya-agent-kit", start=project)
    monkeypatch.syspath_prepend(str(dependency / "tools/auth/src"))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    fake = importlib.import_module("credstore_fake")
    factory = cast(FakeFactory, getattr(fake, "Store"))
    factory(tmp_path).set_system("test-service", secrets={"password": "fixture-value-with-no-authority"})
    monkeypatch.setitem(sys.modules, "credstore", fake)
    provider = VaultCredentialProvider(tmp_path, {"service": CredentialReference(system="test-service", fields=("password",))})
    assert provider.resolve("service").get("password") == "fixture-value-with-no-authority"
    assert (project / "src/gustaw_rag_worker/dependencies.py").read_bytes() == (dependency / "rules/submodule-dependencies.py").read_bytes()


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

    config = load_config(EXAMPLE, production=False)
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
