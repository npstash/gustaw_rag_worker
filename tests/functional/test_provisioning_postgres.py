"""Check database bootstrap grants against PostgreSQL."""
from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from gustaw_rag_worker.config import load_config
from gustaw_rag_worker.provisioning import ProvisioningError, bootstrap_database
from gustaw_rag_worker.secrets_proxy import Secrets

EXAMPLE: Path = Path(__file__).resolve().parents[5] / "local/configs/gustaw_rag_worker/config.example.json"


class Provider(Secrets):
    def __init__(self) -> None:
        self.names: list[str] = []

    def get_secret(self, name: str) -> str:
        self.names.append(name)
        return "fixture-password-" + name


def test_bootstrap_restricts_existing_roles_and_grants(postgres_url: str) -> None:
    async def run() -> None:
        suffix = uuid4().hex[:12]
        app, backup, schema = "app_" + suffix, "backup_" + suffix, "test_" + suffix
        config = load_config(EXAMPLE, production=False)
        database = config.database.model_copy(update={"name": "postgres", "schema_name": schema, "app_user": app, "backup_user": backup, "password_secret": "app", "backup_password_secret": "backup"})
        config = config.model_copy(update={"database": database})
        engine = create_async_engine(postgres_url, hide_parameters=True)
        try:
            provider = Provider()
            with pytest.raises(ProvisioningError, match="create the database role"):
                await bootstrap_database(config, provider, "postgres", "admin", engine=engine)
            async with engine.begin() as connection:
                for role in (app, backup):
                    await connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN'))
            await bootstrap_database(config, provider, "postgres", "admin", engine=engine)
            assert set(provider.names) == {"admin"}
            async with engine.begin() as connection:
                for role in (app, backup):
                    login = await connection.execute(text("SELECT rolcanlogin, rolpassword IS NULL FROM pg_authid WHERE rolname=:role"), {"role": role})
                    assert tuple(login.one()) == (True, True)
                for role in (app, backup):
                    result = await connection.execute(text("SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls FROM pg_roles WHERE rolname=:role"), {"role": role})
                    assert result.scalar_one() is False
                query = text("SELECT has_table_privilege(:role, :table, :privilege)")
                async def allowed(role: str, table: str, privilege: str) -> bool:
                    return bool((await connection.execute(query, {"role": role, "table": schema + "." + table, "privilege": privilege})).scalar_one())
                assert await allowed(app, "principals", "SELECT")
                assert not await allowed(app, "principals", "INSERT")
                assert await allowed(backup, "principals", "SELECT")
                assert not await allowed(backup, "principals", "INSERT")
                await connection.execute(text(f'ALTER TABLE "{schema}".principals OWNER TO "{app}"'))
            with pytest.raises(ProvisioningError, match="privileges outside"):
                await bootstrap_database(config, Provider(), "postgres", "admin", engine=engine)
        finally:
            async with engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                await connection.execute(text(f'DROP OWNED BY "{app}", "{backup}"'))
                await connection.execute(text(f'DROP ROLE IF EXISTS "{app}", "{backup}"'))
            await engine.dispose()
    asyncio.run(run())
