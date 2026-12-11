"""Check administrative command output and the secrets of each command."""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import create_autospec, patch

import pytest
from maya_auth import CredentialStore
from rig import SHORT_TOKEN_SECRET, TOKEN, configuration, write_config

from gustaw_rag_worker import __main__ as cli
from gustaw_rag_worker.backup import RestoreResult
from gustaw_rag_worker.config import AppConfig
from gustaw_rag_worker.credentials import Secrets, SecretSelection
from gustaw_rag_worker.provisioning import ProvisioningError
from gustaw_rag_worker.repository import PostgresRepository
from sqlalchemy.ext.asyncio import AsyncEngine


def test_principal_stores_only_the_digest_of_a_given_token(capsys: pytest.CaptureFixture[str], store: CredentialStore) -> None:
    args = cli.parser().parse_args(["principal", "create", "--id", "operator", "--source", "documents",
                                    "--token-secret", "mcp_reader_token"], namespace=cli.Arguments())
    config = configuration()
    secrets = Secrets(store=store, credentials=config.credentials)
    repository = create_autospec(PostgresRepository, instance=True)
    result = asyncio.run(cli._connected(args, config, secrets,
                                        create_autospec(AsyncEngine, instance=True), repository))
    assert result == 0
    digest = hashlib.sha256(TOKEN.encode()).hexdigest()
    assert repository.provision_principal.await_args.args[:2] == ("operator", digest)
    assert repository.provision_principal.await_args.kwargs == {"source_ids": ("documents",)}
    assert TOKEN not in capsys.readouterr().out
    short = cli.parser().parse_args(["principal", "create", "--id", "operator", "--token-secret", SHORT_TOKEN_SECRET],
                                    namespace=cli.Arguments())
    with pytest.raises(ProvisioningError):
        asyncio.run(cli._connected(short, config, secrets, create_autospec(AsyncEngine, instance=True), repository))


def test_no_command_writes_or_provisions_a_secret() -> None:
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["credentials", "provision", "--id", "personal"], namespace=cli.Arguments())
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["principal", "create", "--credential-ref", "mcp_reader"], namespace=cli.Arguments())


def test_each_command_reads_only_its_secrets() -> None:
    config = configuration()

    def names(*argv: str) -> tuple[str, ...]:
        return cli._command_secrets(cli.parser().parse_args(list(argv), namespace=cli.Arguments()), config)

    assert names("backup-now") == (config.backup.passphrase_secret, config.database.backup_password_secret)
    assert names("restore") == (config.backup.passphrase_secret,)
    assert names("status") == (config.database.password_secret,)
    assert names("migrate", "--admin-secret", "database_admin_password") == ("database_admin_password",)
    assert names("principal", "create", "--admin-secret", "database_admin_password", "--token-secret", "mcp_reader_token") == (
        "database_admin_password", "mcp_reader_token")
    application = names("worker")
    assert application == config.secret_names("app")
    assert config.backup.passphrase_secret not in application
    assert config.database.backup_password_secret not in application


def test_administrative_failure_redacts_details(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("sys.argv", ["gustaw-rag-worker", "migrate"]), patch.object(
        cli, "execute", side_effect=ProvisioningError("private upstream detail")
    ):
        assert cli.main() == 1
    output = capsys.readouterr()
    assert "ProvisioningError" in output.out
    assert "private upstream detail" not in output.out + output.err


def test_restore_dispatch_uses_only_archive_and_target(tmp_path: Path, store: CredentialStore) -> None:
    config = configuration()
    database = config.database.model_copy(update={"password_secret": "restore_target_password"})
    target_config = config.model_copy(update={"database": database})
    target = tmp_path / "isolated"
    restore_config = write_config(tmp_path / "restore.json")
    args = cli.parser().parse_args(["restore", "--archive", "snapshot", "--target", str(target),
                                    "--isolated", "--restore-config", str(restore_config)], namespace=cli.Arguments())
    opened: list[Sequence[SecretSelection]] = []

    def open_secrets(*, config: AppConfig, selections: Sequence[SecretSelection]) -> CredentialStore:
        opened.append(selections)
        return store

    def load_config(path: Path, *, production: bool = True, role: str = "app") -> AppConfig:
        return target_config if path == restore_config else config

    with (
        patch.object(cli, "load_config", side_effect=load_config),
        patch.object(cli, "open_secrets", side_effect=open_secrets),
        patch.object(cli, "database_engine", autospec=True) as database_engine,
        patch.object(cli, "FileArtifactStore", autospec=True) as artifact_store,
        patch.object(cli, "BackupManager", autospec=True) as manager,
    ):
        manager.return_value.restore.return_value = RestoreResult("snapshot", target)
        assert asyncio.run(cli.execute(args)) == 0
        manager.assert_called_once_with(config, Secrets(store=store, credentials=config.credentials), None, None)
        manager.return_value.restore.assert_awaited_once_with(
            "snapshot", target, target_config.database, isolated=True,
            target_secrets=Secrets(store=store, credentials=target_config.credentials))
        database_engine.assert_not_called()
        artifact_store.assert_not_called()
    assert opened == [(SecretSelection(credentials=config.credentials, names=(config.backup.passphrase_secret,)),
                       SecretSelection(credentials=target_config.credentials, names=("restore_target_password",)))]
