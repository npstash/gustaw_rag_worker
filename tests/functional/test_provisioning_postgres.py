"""Check database bootstrap grants against PostgreSQL."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from uuid import uuid4

import pytest
from maya_auth import CredentialStore
from rig import configuration
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from gustaw_rag_worker.credentials import Secrets
from gustaw_rag_worker.provisioning import ProvisioningError, bootstrap_database


@dataclass(frozen=True)
class Provider(Secrets):
    """Give the secrets of the fake store and record the names."""

    names: list[str] = field(default_factory=list)

    def get_secret(self, name: str) -> str:
        self.names.append(name)
        return super().get_secret(name=name)


def test_bootstrap_restricts_existing_roles_and_grants(postgres_url: str, store: CredentialStore) -> None:
    async def run() -> None:
        suffix = uuid4().hex[:12]
        app, backup, schema = "app_" + suffix, "backup_" + suffix, "test_" + suffix
        config = configuration()
        database = config.database.model_copy(update={"name": "postgres", "schema_name": schema, "app_user": app, "backup_user": backup, "password_secret": "database_password", "backup_password_secret": "database_backup_password"})
        config = config.model_copy(update={"database": database})
        engine = create_async_engine(postgres_url, hide_parameters=True)
        try:
            provider = Provider(store=store, credentials=config.credentials)
            with pytest.raises(ProvisioningError, match="create the database role"):
                await bootstrap_database(config, provider, "postgres", "database_admin_password", engine=engine)
            async with engine.begin() as connection:
                for role in (app, backup):
                    await connection.execute(text(f'CREATE ROLE "{role}" NOLOGIN'))
            await bootstrap_database(config, provider, "postgres", "database_admin_password", engine=engine)
            assert set(provider.names) == {"database_admin_password"}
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
                await bootstrap_database(config, Provider(store=store, credentials=config.credentials), "postgres", "database_admin_password", engine=engine)
        finally:
            async with engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                await connection.execute(text(f'DROP OWNED BY "{app}", "{backup}"'))
                await connection.execute(text(f'DROP ROLE IF EXISTS "{app}", "{backup}"'))
            await engine.dispose()
    asyncio.run(run())
