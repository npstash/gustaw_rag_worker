"""Prepare the database through an explicit local administrative operation.

The worker never writes, creates or stores a secret. The operator creates the database roles and their
passwords. This module checks the roles, makes the schema and gives the grants.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from sqlalchemy import URL, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from gustaw_rag_worker.config import AppConfig
from gustaw_rag_worker.repository import PostgresRepository
from gustaw_rag_worker.credentials import Secrets

# The minimum length of a given MCP bearer token: the URL-safe text of 32 random bytes.
MCP_TOKEN_MIN_CHARACTERS: int = 43


class ProvisioningError(RuntimeError):
    """Report an administrative failure without credential or response content."""


def mcp_token_digest(token: str) -> str:
    """The SHA-256 digest of a given MCP bearer token. The database keeps only this digest."""
    if len(token) < MCP_TOKEN_MIN_CHARACTERS or any(character.isspace() for character in token):
        raise ProvisioningError("The MCP token is too short or contains white space")
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class DatabaseProvisioningResult:
    schema: str
    application_role: str
    backup_role: str


def _identifier(value: str) -> str:
    if re.fullmatch(r"[a-z_][a-z0-9_]*", value) is None:
        raise ProvisioningError("Database administrative identifier is invalid")
    return '"' + value + '"'


async def bootstrap_database(config: AppConfig, secrets: Secrets, admin_user: str,
                             admin_secret: str, *, engine: AsyncEngine | None = None) -> DatabaseProvisioningResult:
    """Use a separate administrator to restrict the existing roles and to make the application schema."""
    database = config.database
    admin, app, backup, schema = (_identifier(value) for value in (admin_user, database.app_user, database.backup_user, database.schema_name))
    if len({admin, app, backup}) != 3 or admin_secret in (database.password_secret, database.backup_password_secret):
        raise ProvisioningError("Database administration requires a separate role and secret")
    admin_password = secrets.get_secret(name=admin_secret)
    owned = engine is None
    connection_engine = engine or create_async_engine(URL.create("postgresql+asyncpg", username=admin_user, password=admin_password,
        host=database.host, port=database.port, database=database.name), hide_parameters=True)
    try:
        async with connection_engine.begin() as connection:
            administrator = await connection.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user"))
            if administrator.scalar_one_or_none() is not True:
                raise ProvisioningError("Database bootstrap requires the explicit administrative role")
            await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            for role_name, role in ((database.app_user, app), (database.backup_user, backup)):
                previous = await connection.execute(text("SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR EXISTS(SELECT 1 FROM pg_auth_members m WHERE m.member=r.oid) OR EXISTS(SELECT 1 FROM pg_database d WHERE d.datdba=r.oid) OR EXISTS(SELECT 1 FROM pg_namespace n WHERE n.nspowner=r.oid) OR EXISTS(SELECT 1 FROM pg_class c WHERE c.relowner=r.oid) FROM pg_roles r WHERE rolname=:role"), {"role": role_name})
                state = previous.scalar_one_or_none()
                if state is None:
                    raise ProvisioningError("The operator must create the database role and its password first")
                if state is True:
                    raise ProvisioningError("Existing database role has privileges outside the application contract")
                await connection.execute(text(f"ALTER ROLE {role} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"))
        await PostgresRepository(connection_engine, database.schema_name).initialize()
        async with connection_engine.begin() as connection:
            await connection.execute(text(f"REVOKE ALL ON SCHEMA {schema} FROM PUBLIC"))
            await connection.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            await connection.execute(text(f"GRANT CONNECT ON DATABASE {_identifier(database.name)} TO {app},{backup}"))
            await connection.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {app},{backup}"))
            await connection.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM PUBLIC,{app},{backup}"))
            await connection.execute(text(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {schema} FROM PUBLIC,{app},{backup}"))
            await connection.execute(text(f"GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {schema} TO {app}"))
            await connection.execute(text(f"GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {app}"))
            await connection.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA {schema} TO {backup}"))
            await connection.execute(text(f"GRANT SELECT ON ALL SEQUENCES IN SCHEMA {schema} TO {backup}"))
            await connection.execute(text(f"REVOKE INSERT,UPDATE,DELETE ON {schema}.principals,{schema}.grants FROM {app}"))
        return DatabaseProvisioningResult(database.schema_name, database.app_user, database.backup_user)
    except SQLAlchemyError:
        raise ProvisioningError("Database administrative operation failed") from None
    finally:
        if owned:
            await connection_engine.dispose()
