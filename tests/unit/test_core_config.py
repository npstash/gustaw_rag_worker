"""Check strict public configuration and the boundaries of the secrets."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from gustaw_rag_worker.config import AppConfig, CredentialsConfig, SecretConfig, load_config
from gustaw_rag_worker.secrets_proxy import SecretError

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
    credentials = CredentialsConfig(vault="", secrets={
        config.database.backup_password_secret: SecretConfig(env="GUSTAW_RAG_WORKER_DATABASE_BACKUP_PASSWORD"),
        config.backup.passphrase_secret: SecretConfig(env="GUSTAW_RAG_WORKER_BORG_PASSPHRASE"),
    })
    production = config.model_copy(update={"example_only": False, "backup": backup, "storage": storage, "credentials": credentials})
    production.validate_production(role="backup")
    with pytest.raises(ValueError):
        production.validate_production(role="app")


def test_example_names_the_place_of_each_secret() -> None:
    config = load_config(EXAMPLE, production=False)
    assert config.credentials.vault == ""
    for role in ("app", "backup"):
        config.validate_secrets(config.secret_names(role))
    envs = [secret.env for secret in config.credentials.secrets.values()]
    assert all(env is not None and env.startswith("GUSTAW_RAG_WORKER_") for env in envs) and len(set(envs)) == len(envs)
    with pytest.raises(ValueError, match="placeholder"):
        config.model_copy(update={"credentials": config.credentials.model_copy(update={"vault": "vault-rag_worker"})}).validate_secrets(
            config.secret_names("backup"))
    with pytest.raises(ValueError, match="missing"):
        config.validate_secrets(("absent",))


def test_environment_secrets_of_a_role_without_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from gustaw_rag_worker import __main__ as cli

    config = load_config(EXAMPLE, production=False)
    passphrase = tmp_path / "passphrase"
    passphrase.write_text("fixture-passphrase-with-no-authority\n", encoding="utf-8")
    monkeypatch.setenv("GUSTAW_RAG_WORKER_DATABASE_BACKUP_PASSWORD", "fixture-password-with-no-authority")
    monkeypatch.setenv("GUSTAW_RAG_WORKER_BORG_PASSPHRASE_FILE", str(passphrase))
    monkeypatch.setenv("GUSTAW_RAG_WORKER_DATABASE_PASSWORD", "fixture-application-value")

    def no_lookup(name: str) -> Path:
        raise AssertionError("the environment provider needs no dependency lookup")

    monkeypatch.setattr(cli, "find_dependency", no_lookup)
    secrets = cli.open_secrets(config, config.secret_names("backup"))
    assert secrets.get_secret(config.database.backup_password_secret) == "fixture-password-with-no-authority"
    assert secrets.get_secret(config.backup.passphrase_secret) == "fixture-passphrase-with-no-authority"
    assert "GUSTAW_RAG_WORKER_DATABASE_BACKUP_PASSWORD" not in os.environ and "GUSTAW_RAG_WORKER_BORG_PASSPHRASE_FILE" not in os.environ
    assert os.environ["GUSTAW_RAG_WORKER_DATABASE_PASSWORD"] == "fixture-application-value"
    with pytest.raises(SecretError):
        secrets.get_secret(config.database.password_secret)
    with pytest.raises(SecretError):
        cli.open_secrets(config, config.secret_names("backup"))


def test_vault_secrets_come_from_the_vault_found_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib
    import sys
    from typing import Protocol, cast

    from gustaw_rag_worker import __main__ as cli
    from gustaw_rag_worker import secrets_proxy
    from gustaw_rag_worker.dependencies import find

    class FakeStore(Protocol):
        def set_system(self, system: str, *, secrets: dict[str, str]) -> object: ...

    class FakeFactory(Protocol):
        def __call__(self, home: Path) -> FakeStore: ...

    project = Path(__file__).resolve().parents[2]
    kit = find("maya-agent-kit", start=project)
    monkeypatch.syspath_prepend(str(kit / "tools/auth/src"))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    fake = importlib.import_module("credstore_fake")
    config = load_config(EXAMPLE, production=False)
    refs = config.credentials.secrets
    passphrase, password = refs[config.backup.passphrase_secret], refs[config.database.backup_password_secret]
    secrets = {name: ref.model_copy(update={"entry": "fixture " + name}) for name, ref in refs.items()}
    config = config.model_copy(update={"credentials": CredentialsConfig(vault="vault-rag_worker", secrets=secrets)})
    vault_home = tmp_path / "vault-rag_worker"
    factory = cast(FakeFactory, getattr(fake, "Store"))
    factory(vault_home).set_system("fixture " + config.backup.passphrase_secret, secrets={passphrase.key or "": "fixture-vault-passphrase"})
    factory(vault_home).set_system("fixture " + config.database.backup_password_secret, secrets={password.key or "": "fixture-vault-password"})
    found: list[str] = []
    loaded: list[Path] = []

    def lookup(name: str) -> Path:
        found.append(name)
        return vault_home if name == "vault-rag_worker" else tmp_path / name

    def load(tool_dir: Path) -> secrets_proxy.GetCredential:
        loaded.append(tool_dir)
        return cast(secrets_proxy.GetCredential, getattr(fake, "get_credential"))

    monkeypatch.setattr(cli, "find_dependency", lookup)
    monkeypatch.setattr(secrets_proxy, "load_get_credential", load)
    monkeypatch.setenv("GUSTAW_RAG_WORKER_BORG_PASSPHRASE", "fixture-environment-value")
    opened = cli.open_secrets(config, config.secret_names("backup"))
    assert opened.get_secret(config.backup.passphrase_secret) == "fixture-vault-passphrase"
    assert opened.get_secret(config.database.backup_password_secret) == "fixture-vault-password"
    assert found == ["vault-rag_worker", "maya-agent-kit"]
    assert loaded == [tmp_path / "maya-agent-kit" / "tools" / "auth"]
    assert os.environ["GUSTAW_RAG_WORKER_BORG_PASSPHRASE"] == "fixture-environment-value"
    with pytest.raises(SecretError):
        cli.open_secrets(config, (config.database.password_secret,))


def test_reference_code_copies_are_unchanged() -> None:
    from gustaw_rag_worker.dependencies import find

    project = Path(__file__).resolve().parents[2]
    kit = find("maya-agent-kit", start=project)
    package = project / "src/gustaw_rag_worker"
    assert (package / "dependencies.py").read_bytes() == (kit / "rules/submodule-dependencies.py").read_bytes()
    assert (package / "secrets_proxy.py").read_bytes() == (kit / "tools/auth/src/secrets_proxy.py").read_bytes()
    sections = [line for line in (project / "dependencies.txt").read_text(encoding="utf-8").splitlines() if line.startswith("[")]
    assert sections == ["[maya-agent-kit]", "[vault-rag_worker]"]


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
