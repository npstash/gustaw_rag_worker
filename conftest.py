"""Keep pytest temporary files inside this project. Give the credential store of the test process.

maya-auth gives one store and one preload to each process. The fixture ``store`` makes the fake store one time
and preloads each secret of the test configuration, as the service does at its start.
"""

from collections.abc import Iterator
from importlib.machinery import ModuleSpec
from importlib.util import find_spec
import os
from pathlib import Path
import subprocess
from shlex import quote

import pytest
from maya_auth import CredentialStore, CredentialStoreFactory
from rig import CREDENTIALS, FAKE_SECRETS, VALUES

from gustaw_rag_worker.credentials import SecretSelection, preload

PROJECT_ASSETS: Path = Path(__file__).resolve().parent / ".local_assets"
BASE_TEMP: Path = PROJECT_ASSETS / "pytest" / str(os.getpid())


def pytest_configure(config: pytest.Config) -> None:
    if config.option.basetemp:
        return
    BASE_TEMP.parent.mkdir(parents=True, exist_ok=True)
    config.option.basetemp = str(BASE_TEMP)


@pytest.fixture(scope="session")
def store() -> CredentialStore:
    made: CredentialStore = CredentialStoreFactory.fake(secrets=FAKE_SECRETS)
    preload(store=made, selections=(SecretSelection(credentials=CREDENTIALS, names=tuple(VALUES)),))
    return made


@pytest.fixture(scope="session")
def postgres_url(tmp_path_factory: pytest.TempPathFactory) -> "Iterator[str]":
    """Start real PostgreSQL with pgvector on a private local socket."""
    spec: ModuleSpec | None = find_spec("pgserver")
    if spec is None or spec.origin is None:
        pytest.fail("Install the pinned pgserver test dependency with run.sh test")
    binary: Path = Path(spec.origin).parent / "pginstall" / "bin"
    data: Path = tmp_path_factory.mktemp("postgres")
    socket_directory: Path = PROJECT_ASSETS / "s"
    socket_directory.mkdir(mode=0o700, exist_ok=True)
    socket_directory.chmod(0o700)
    port: int = 20000 + os.getpid() % 40000
    log: Path = data / "server.log"
    commands: list[list[str]] = [
        [str(binary / "initdb"), "-D", str(data), "-U", "postgres", "--auth=trust", "--no-locale", "-E", "UTF8"],
        [str(binary / "pg_ctl"), "-D", str(data), "-l", str(log), "-o",
         f"-k {quote(str(socket_directory))} -p {port} -c listen_addresses=''", "-w", "start"],
    ]
    try:
        for command in commands:
            result: subprocess.CompletedProcess[str] = subprocess.run(command, capture_output=True, text=True, check=False)
            if result.returncode:
                pytest.fail("Test PostgreSQL startup failed: " + result.stderr + result.stdout)
        result = subprocess.run(
            [str(binary / "psql"), "-h", str(socket_directory), "-p", str(port), "-U", "postgres", "-d", "postgres",
             "-v", "ON_ERROR_STOP=1", "-c", "CREATE EXTENSION IF NOT EXISTS vector"],
            capture_output=True, text=True, check=False,
        )
        if result.returncode:
            pytest.fail("Test pgvector initialization failed: " + result.stderr)
        yield f"postgresql+asyncpg://postgres@/postgres?host={socket_directory}&port={port}"
    finally:
        subprocess.run([str(binary / "pg_ctl"), "-D", str(data), "-m", "immediate", "-w", "stop"],
                       capture_output=True, text=True, check=False)
