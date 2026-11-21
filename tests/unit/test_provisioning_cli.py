"""Check administrative command output and the secrets of each command."""
from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterable
from pathlib import Path
from unittest.mock import create_autospec, patch

import pytest

from gustaw_rag_worker import __main__ as cli
from gustaw_rag_worker.backup import RestoreResult
from gustaw_rag_worker.config import AppConfig, load_config
from gustaw_rag_worker.provisioning import ProvisioningError
from gustaw_rag_worker.repository import PostgresRepository
from gustaw_rag_worker.secrets_proxy import SecretError, Secrets
from sqlalchemy.ext.asyncio import AsyncEngine

EXAMPLE: Path = Path(__file__).resolve().parents[5] / "local/configs/gustaw_rag_worker/config.example.json"
TOKEN: str = "fixture-token-with-no-authority-0123456789abcdef"


class GivenSecrets(Secrets):
    """Give the fixture values of a mapping. A missing name is a SecretError."""

    def __init__(self, values: dict[str, str]) -> None:
        self.values: dict[str, str] = values

    def get_secret(self, name: str) -> str:
        if name not in self.values:
            raise SecretError("the configuration names no secret " + repr(name))
        return self.values[name]


def test_principal_stores_only_the_digest_of_a_given_token(capsys: pytest.CaptureFixture[str]) -> None:
    args = cli.parser().parse_args(["principal", "create", "--id", "operator", "--source", "documents",
                                    "--token-secret", "mcp_reader_token"], namespace=cli.Arguments())
    config = load_config(EXAMPLE, production=False)
    repository = create_autospec(PostgresRepository, instance=True)
    result = asyncio.run(cli._connected(args, config, GivenSecrets({"mcp_reader_token": TOKEN}),
                                        create_autospec(AsyncEngine, instance=True), repository))
    assert result == 0
    digest = hashlib.sha256(TOKEN.encode()).hexdigest()
    assert repository.provision_principal.await_args.args[:2] == ("operator", digest)
    assert repository.provision_principal.await_args.kwargs == {"source_ids": ("documents",)}
    assert TOKEN not in capsys.readouterr().out
    with pytest.raises(ProvisioningError):
        asyncio.run(cli._connected(args, config, GivenSecrets({"mcp_reader_token": "short"}),
                                   create_autospec(AsyncEngine, instance=True), repository))


def test_no_command_writes_or_provisions_a_secret() -> None:
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["credentials", "provision", "--id", "personal-example"], namespace=cli.Arguments())
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["principal", "create", "--credential-ref", "mcp_reader"], namespace=cli.Arguments())


def test_each_command_reads_only_its_secrets() -> None:
    config = load_config(EXAMPLE, production=False)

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


def test_restore_dispatch_uses_only_archive_and_target(tmp_path: Path) -> None:
    config = load_config(EXAMPLE, production=False)
    target = tmp_path / "isolated"
    args = cli.parser().parse_args(["restore", "--archive", "snapshot", "--target", str(target),
                                    "--isolated", "--restore-config", str(EXAMPLE)], namespace=cli.Arguments())
    archive_secrets = GivenSecrets({})
    target_secrets = GivenSecrets({})
    opened: list[tuple[str, ...]] = []

    def open_secrets(source: AppConfig, names: Iterable[str]) -> Secrets:
        opened.append(tuple(names))
        return archive_secrets if len(opened) == 1 else target_secrets

    with (
        patch.object(cli, "load_config", return_value=config),
        patch.object(cli, "open_secrets", side_effect=open_secrets),
        patch.object(cli, "database_engine", autospec=True) as database_engine,
        patch.object(cli, "FileArtifactStore", autospec=True) as artifact_store,
        patch.object(cli, "BackupManager", autospec=True) as manager,
    ):
        manager.return_value.restore.return_value = RestoreResult("snapshot", target)
        assert asyncio.run(cli.execute(args)) == 0
        manager.assert_called_once_with(config, archive_secrets, None, None)
        manager.return_value.restore.assert_awaited_once_with("snapshot", target, config.database,
                                                              isolated=True, target_secrets=target_secrets)
        database_engine.assert_not_called()
        artifact_store.assert_not_called()
    assert opened == [(config.backup.passphrase_secret,), (config.database.password_secret,)]
