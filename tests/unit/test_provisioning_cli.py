"""Check administrative command output and provider writes."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from unittest.mock import create_autospec, patch

import pytest

from gustaw_rag_worker import __main__ as cli
from gustaw_rag_worker.backup import RestoreResult
from gustaw_rag_worker.config import CredentialReference, load_config
from gustaw_rag_worker.credentials import CredentialProvider
from gustaw_rag_worker.provisioning import ConfigCredentialAdministrator, CredentialAdministrator, ProvisioningError, generate_mcp_token
from gustaw_rag_worker.repository import PostgresRepository
from sqlalchemy.ext.asyncio import AsyncEngine

EXAMPLE: Path = Path(__file__).resolve().parents[5] / "local/configs/gustaw_rag_worker/config.example.json"


def test_principal_generates_and_stores_random_token(capsys: pytest.CaptureFixture[str]) -> None:
    args = cli.parser().parse_args(["principal", "create", "--id", "operator", "--source", "documents",
                                    "--credential-ref", "operator_token"], namespace=cli.Arguments())
    config = load_config(EXAMPLE, production=False)
    administrator = create_autospec(CredentialAdministrator, instance=True)
    repository = create_autospec(PostgresRepository, instance=True)
    digests: list[str] = []
    with patch.object(cli, "credential_administrator", return_value=administrator):
        for _ in range(2):
            result = asyncio.run(cli._connected(args, config, create_autospec(CredentialProvider, instance=True),
                                                create_autospec(AsyncEngine, instance=True), repository))
            assert result == 0
            reference, fields = administrator.write.call_args.args
            assert reference == "operator_token"
            assert administrator.write.call_args.kwargs == {"create_only": True}
            token: str = fields["token"]
            digest = hashlib.sha256(token.encode()).hexdigest()
            assert repository.provision_principal.await_args.args[:2] == ("operator", digest)
            assert repository.provision_principal.await_args.kwargs == {"source_ids": ("documents",)}
            assert token not in capsys.readouterr().out
            digests.append(digest)
    assert digests[0] != digests[1]


def test_administrative_failure_redacts_details(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("sys.argv", ["gustaw-rag-worker", "migrate"]), patch.object(
        cli, "execute", side_effect=ProvisioningError("private upstream detail")
    ):
        assert cli.main() == 1
    output = capsys.readouterr()
    assert "ProvisioningError" in output.out
    assert "private upstream detail" not in output.out + output.err

def test_token_reference_cannot_replace_existing_credentials(tmp_path: Path) -> None:
    path = tmp_path / "credentials.json"
    config = load_config(EXAMPLE, production=False).credentials.model_copy(update={
        "provider": "config", "config_file": str(path),
        "references": {"operator_token": CredentialReference(system="operator", fields=("token",))},
    })
    administrator = ConfigCredentialAdministrator(config)
    generate_mcp_token(administrator, "operator_token")
    first = path.read_bytes()
    with pytest.raises(ProvisioningError, match="new credential reference"):
        generate_mcp_token(administrator, "operator_token")
    assert path.read_bytes() == first

def test_restore_dispatch_uses_only_archive_and_target(tmp_path: Path) -> None:
    config = load_config(EXAMPLE, production=False)
    target = tmp_path / "isolated"
    args = cli.parser().parse_args(["restore", "--archive", "snapshot", "--target", str(target),
                                    "--isolated", "--restore-config", str(EXAMPLE)], namespace=cli.Arguments())
    archive_provider = create_autospec(CredentialProvider, instance=True)
    target_provider = create_autospec(CredentialProvider, instance=True)
    with (
        patch.object(cli, "load_config", return_value=config),
        patch.object(cli, "credential_provider", side_effect=[archive_provider, target_provider]),
        patch.object(cli, "database_engine", autospec=True) as database_engine,
        patch.object(cli, "FileArtifactStore", autospec=True) as artifact_store,
        patch.object(cli, "BackupManager", autospec=True) as manager,
    ):
        manager.return_value.restore.return_value = RestoreResult("snapshot", target)
        assert asyncio.run(cli.execute(args)) == 0
        manager.assert_called_once_with(config, archive_provider, None, None)
        manager.return_value.restore.assert_awaited_once_with("snapshot", target, config.database,
                                                              isolated=True, target_credentials=target_provider)
        database_engine.assert_not_called()
        artifact_store.assert_not_called()
        archive_provider.resolve.assert_not_called()
