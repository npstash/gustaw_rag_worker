"""Run isolated service roles and local maintenance commands."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import signal
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import httpx
import uvicorn
from sqlalchemy.ext.asyncio import AsyncEngine
from maya_auth import CredentialStore, CredentialStoreFactory
from pydantic import SecretStr

from gustaw_rag_worker.artifacts import FileArtifactStore
from gustaw_rag_worker.backup import BackupError, BackupManager
from gustaw_rag_worker.config import AppConfig, load_config
from gustaw_rag_worker.credentials import Secrets, SecretSelection, preload
from gustaw_rag_worker.gateway import create_gateway
from gustaw_rag_worker.media import FFmpegMediaProcessor
from gustaw_rag_worker.models import ModelError
from gustaw_rag_worker.pipeline import WorkerPipeline, embedding_profile_id, processing_profile_id
from gustaw_rag_worker.provisioning import ProvisioningError, bootstrap_database, mcp_token_digest
from gustaw_rag_worker.repository import PostgresRepository, database_engine
from gustaw_rag_worker.retrieval import HttpRetrievalClient, RetrievalService, create_internal_app
from gustaw_rag_worker.runtime import connectors, model_runtime, validate_capabilities
from gustaw_rag_worker.storage import StorageChecker, StorageError


class Arguments(argparse.Namespace):
    command: str
    action: str | None
    config: Path
    capabilities: Path | None
    runtime_dir: Path
    local: bool
    isolated: bool
    id: str | None
    token_secret: str | None
    admin_user: str | None
    admin_secret: str | None
    source: list[str]
    archive: str | None
    target: Path | None
    restore_config: Path | None
    profile: str | None
    once: bool


def parser() -> argparse.ArgumentParser:
    result: argparse.ArgumentParser = argparse.ArgumentParser(prog="gustaw-rag-worker")
    result.add_argument("command", choices=["serve", "worker", "internal", "mcp", "storage-check", "config", "doctor", "health",
        "migrate", "status", "sources", "jobs", "principal", "reindex", "backup-init", "backup-now",
        "backup-scheduler", "backup-status", "backup-list", "restore"])
    result.add_argument("action", nargs="?")
    result.add_argument("--config", type=Path, default=Path("/run/config/config.json"))
    result.add_argument("--capabilities", type=Path)
    result.add_argument("--runtime-dir", type=Path, default=Path("/run/private"))
    result.add_argument("--local", action="store_true")
    result.add_argument("--isolated", action="store_true")
    result.add_argument("--once", action="store_true")
    result.add_argument("--id")
    result.add_argument("--admin-user")
    result.add_argument("--admin-secret")
    result.add_argument("--token-secret")
    result.add_argument("--source", action="append", default=[])
    result.add_argument("--archive")
    result.add_argument("--target", type=Path)
    result.add_argument("--restore-config", type=Path)
    result.add_argument("--profile")
    return result


def emit(value: object) -> None:
    print(json.dumps(value, sort_keys=True, default=str))


def _required(value: str | None, name: str) -> str:
    if not value:
        raise ValueError("Missing " + name)
    return value


def open_secrets(*, config: AppConfig, selections: Sequence[SecretSelection]) -> CredentialStore:
    """Make the credential store of the process at the socket of `config`, and preload the secrets of `selections`."""
    store: CredentialStore = CredentialStoreFactory.default(socket=config.credentials.socket)
    preload(store=store, selections=selections)
    return store


def _selection(config: AppConfig, names: Sequence[str]) -> SecretSelection:
    """The secrets `names` of `config`. Each name must have a place in the configuration."""
    selected: tuple[str, ...] = tuple(dict.fromkeys(names))
    config.validate_secrets(selected)
    return SecretSelection(credentials=config.credentials, names=selected)


def _command_secrets(arguments: Arguments, config: AppConfig) -> tuple[str, ...]:
    """The secrets of a command. A process gets only the secrets that its command uses."""
    if arguments.command in ("internal", "worker", "mcp"):
        return config.secret_names("app")
    if arguments.command.startswith("backup"):
        return config.secret_names("backup")
    if arguments.command == "restore":
        return (config.backup.passphrase_secret,)
    if arguments.command in ("migrate", "principal"):
        names: list[str] = [_required(arguments.admin_secret, "administrator secret")]
        if arguments.command == "principal" and arguments.action == "create":
            names.append(_required(arguments.token_secret, "MCP token secret"))
        return tuple(names)
    return (config.database.password_secret,)


async def _supervise(arguments: Arguments) -> int:
    children: list[asyncio.subprocess.Process] = []
    stop: asyncio.Event = asyncio.Event()
    loop: asyncio.AbstractEventLoop = asyncio.get_running_loop()
    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, stop.set)
    try:
        for role in ("internal", "worker", "mcp"):
            command: list[str] = [sys.executable, "-m", "gustaw_rag_worker", role,
                "--config", str(arguments.config), "--runtime-dir", str(arguments.runtime_dir)]
            if arguments.capabilities is not None:
                command.extend(("--capabilities", str(arguments.capabilities)))
            children.append(await asyncio.create_subprocess_exec(*command))
        waiters: list[asyncio.Task[object]] = []
        for child in children:
            async def wait(process: asyncio.subprocess.Process = child) -> object:
                return await process.wait()
            waiters.append(asyncio.create_task(wait()))
        async def interrupted() -> object:
            await stop.wait()
            return None
        waiters.append(asyncio.create_task(interrupted()))
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        for task in waiters:
            task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)
        return 0 if stop.is_set() else 1
    finally:
        for child in children:
            if child.returncode is None:
                child.terminate()
        for child in children:
            try:
                await asyncio.wait_for(child.wait(), 10.0)
            except TimeoutError:
                child.kill()
                await child.wait()


async def execute(arguments: Arguments) -> int:
    role: Literal["app", "backup"] = "backup" if arguments.command.startswith("backup") or arguments.command == "restore" else "app"
    production: bool = arguments.command in ("serve", "worker", "internal", "mcp", "backup-init", "backup-now", "backup-scheduler", "backup-status", "backup-list", "restore")
    if arguments.command == "config" and arguments.action != "validate":
        raise ValueError("Use config validate")
    config: AppConfig = load_config(arguments.config, production=production, role=role)
    if arguments.command == "config":
        config.validate_production(role=role)
        emit({"configuration": "valid"})
        return 0
    if arguments.command == "storage-check":
        identity = StorageChecker(config.storage).check()[0]
        if Path("/database-volume").stat().st_dev != identity.device:
            raise StorageError("Database directory must be on the configured primary disk")
        emit({"primary_storage": "verified"})
        return 0
    if arguments.command == "doctor":
        checks: dict[str, object] = {"configuration_sha256": hashlib.sha256(config.model_dump_json().encode()).hexdigest(),
                                   "processing_profile": processing_profile_id(config), "live_services_verified": False}
        try:
            config.validate_production()
            checks["production_configuration"] = True
        except ValueError:
            checks["production_configuration"] = False
        capability_path: Path = arguments.capabilities or arguments.config.with_name("capabilities.json")
        try:
            validate_capabilities(capability_path, config)
            checks["capability_file"] = "matches_configuration"
        except ModelError as error:
            checks["capability_file"] = error.code
        emit(checks)
        return 0 if checks["production_configuration"] and checks["capability_file"] == "matches_configuration" else 1
    if arguments.command == "health":
        if not arguments.local:
            raise ValueError("Health checks require --local")
        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            response: httpx.Response = await client.get("http://" + config.rag.internal_bind + "/internal/health")
            return 0 if response.status_code == 200 else 1
    if arguments.command in ("sources", "jobs", "principal", "reindex", "migrate"):
        config.validate_production()
    if (production and arguments.command != "restore") or arguments.command in ("sources", "migrate"):
        StorageChecker(config.storage).check(require_backup=role == "backup")
    if arguments.command == "serve":
        return await _supervise(arguments)
    if arguments.command == "restore":
        if not arguments.isolated or arguments.target is None or arguments.restore_config is None:
            raise ValueError("Restore requires --isolated, --target and --restore-config")
        target_config = load_config(arguments.restore_config, production=False)
        store: CredentialStore = open_secrets(config=config, selections=(
            _selection(config, _command_secrets(arguments, config)),
            _selection(target_config, (target_config.database.password_secret,))))
        recovery = BackupManager(config, Secrets(store=store, credentials=config.credentials), None, None)
        restored = await recovery.restore(_required(arguments.archive, "archive"), arguments.target,
                                          target_config.database, isolated=True,
                                          target_secrets=Secrets(store=store, credentials=target_config.credentials))
        emit(asdict(restored))
        return 0
    database = config.database
    if arguments.command in ("migrate", "principal"):
        admin_user = _required(arguments.admin_user, "database administrator")
        admin_secret = _required(arguments.admin_secret, "administrator secret")
        if admin_user in (database.app_user, database.backup_user) or admin_secret in (database.password_secret, database.backup_password_secret):
            raise ProvisioningError("Use a separate administrative role and secret")
        secrets: Secrets = Secrets(store=open_secrets(config=config, selections=(
            _selection(config, _command_secrets(arguments, config)),)), credentials=config.credentials)
        if arguments.command == "migrate":
            emit(asdict(await bootstrap_database(config, secrets, admin_user, admin_secret)))
            return 0
        database = database.model_copy(update={"app_user": admin_user, "password_secret": admin_secret})
    else:
        secrets = Secrets(store=open_secrets(config=config, selections=(
            _selection(config, _command_secrets(arguments, config)),)), credentials=config.credentials)
    if role == "backup":
        database = database.model_copy(update={"app_user": database.backup_user, "password_secret": database.backup_password_secret})
    engine: AsyncEngine = database_engine(database, secrets)
    repository: PostgresRepository = PostgresRepository(engine, database.schema_name, config.worker.source_access_ttl_seconds)
    try:
        return await _connected(arguments, config, secrets, engine, repository)
    finally:
        await engine.dispose()


async def _connected(arguments: Arguments, config: AppConfig, secrets: Secrets,
                     engine: AsyncEngine, repository: PostgresRepository) -> int:
    if arguments.command == "status":
        emit({"jobs": await repository.job_counts(), "index_generation": await repository.index_generation(),
              "imports_paused": (Path(config.storage.data_root) / ".paused").exists()})
        return 0
    if arguments.command == "sources":
        marker: Path = Path(config.storage.data_root) / ".paused"
        if arguments.action == "pause":
            marker.touch(mode=0o600)
        elif arguments.action == "resume":
            marker.unlink(missing_ok=True)
        else:
            raise ValueError("Use sources pause or sources resume")
        emit({"imports_paused": marker.exists()})
        return 0
    if arguments.command == "jobs":
        if arguments.action != "retry":
            raise ValueError("Use jobs retry")
        emit({"retried": await repository.retry_jobs(arguments.id)})
        return 0
    if arguments.command == "reindex":
        profile: str = processing_profile_id(config)
        if arguments.profile is not None and arguments.profile != profile:
            raise ValueError("Reindex profile must match the active configuration")
        emit({"queued": await repository.reindex(profile), "profile": profile})
        return 0
    if arguments.command == "principal":
        principal_id: str = _required(arguments.id, "principal id")
        if arguments.action == "revoke":
            await repository.revoke_principal(principal_id)
        elif arguments.action == "create":
            digest: str = mcp_token_digest(secrets.get_secret(name=_required(arguments.token_secret, "MCP token secret")))
            await repository.provision_principal(principal_id, digest,
                datetime.now(timezone.utc) + timedelta(days=config.mcp.token_ttl_days), source_ids=tuple(arguments.source))
        else:
            raise ValueError("Use principal create or principal revoke")
        emit({"principal": principal_id, "action": arguments.action})
        return 0
    artifacts: FileArtifactStore = FileArtifactStore(Path(config.storage.data_root) / "artifacts")
    if arguments.command.startswith("backup"):
        manager: BackupManager = BackupManager(config, secrets, repository, artifacts)
        if arguments.command == "backup-init":
            await manager.initialize_repository()
            emit({"backup_repository": "initialized", "recovery_key_export_required": True})
        elif arguments.command == "backup-status":
            emit(manager.status())
        elif arguments.command == "backup-list":
            emit({"archives": await manager.archives()})
        elif arguments.command == "backup-now":
            emit(asdict(await manager.backup_now()))
        else:
            while True:
                try:
                    outcome = await manager.backup_if_due()
                    if outcome is not None:
                        emit(asdict(outcome))
                except BackupError:
                    emit({"backup": "failed", "recovery_ready": False})
                await asyncio.sleep(min(60, config.backup.interval_seconds))
        return 0
    capability_path: Path = arguments.capabilities or arguments.config.with_name("capabilities.json")
    async with httpx.AsyncClient(trust_env=False, timeout=config.worker.http_timeout_seconds) as client:
        if arguments.command == "mcp":
            service = HttpRetrievalClient(client, "http://" + config.rag.internal_bind)
            gateway = create_gateway(service, repository, config.mcp)
            key: str = secrets.get_secret(name=config.mcp.tls_private_key_secret)
            with os.fdopen(os.memfd_create("mcp-tls", os.MFD_CLOEXEC), "wb") as private:
                os.fchmod(private.fileno(), 0o600)
                private.write(key.encode())
                private.flush()
                private.seek(0)
                server = uvicorn.Server(uvicorn.Config(gateway, host=config.mcp.listen_host, port=config.mcp.port,
                    ssl_keyfile=f"/proc/self/fd/{private.fileno()}", ssl_certfile=config.mcp.tls_certificate, access_log=False, log_level="warning"))
                await server.serve()
            return 0
        async with model_runtime(config, secrets, capability_path) as models:
            if arguments.command == "internal":
                retrieval = RetrievalService(repository, models, config.rag, embedding_profile_id(config),
                    SecretStr(secrets.get_secret(name=config.rag.cursor_key_secret)), read_max_characters=config.mcp.read_max_characters)
                app = create_internal_app(retrieval, repository)
                host, _, port = config.rag.internal_bind.rpartition(":")
                server = uvicorn.Server(uvicorn.Config(app, host=host, port=int(port), access_log=False, log_level="warning"))
                await server.serve()
                return 0
            if arguments.command == "worker":
                media = FFmpegMediaProcessor(models, Path(config.storage.data_root) / ".media",
                    part_bytes=config.audio.part_max_bytes, overlap_seconds=config.audio.overlap_seconds,
                    timeout=float(config.worker.audio_timeout_seconds), max_pixels=config.worker.image_max_pixels)
                worker = WorkerPipeline(repository, artifacts, connectors(config, secrets, client), models, config, media,
                    storage_check=StorageChecker(config.storage).check)
                if arguments.once:
                    emit({"processed": await worker.run_once()})
                else:
                    stop: asyncio.Event = asyncio.Event()
                    for number in (signal.SIGINT, signal.SIGTERM):
                        asyncio.get_running_loop().add_signal_handler(number, stop.set)
                    await worker.run(stop)
                return 0
    raise ValueError("Unsupported command")


def main() -> int:
    arguments: Arguments = parser().parse_args(namespace=Arguments())
    try:
        return asyncio.run(execute(arguments))
    except Exception as error:
        # Dependency exceptions can carry secrets or source text. Emit only the error class.
        emit({"status": "failed", "error": type(error).__name__})
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
