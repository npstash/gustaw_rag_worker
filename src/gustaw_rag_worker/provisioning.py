"""Provision credentials through explicit local administrative operations."""
from __future__ import annotations

import asyncio
import base64
import fcntl
import hashlib
import hmac
import importlib
import json
import os
import re
import secrets
import stat
import webbrowser
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from sqlalchemy import URL, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from gustaw_rag_worker.config import AppConfig, CredentialsConfig, GoogleAccountConfig, GoogleConfig, reject_placeholder
from gustaw_rag_worker.credentials import CredentialError, CredentialProvider
from gustaw_rag_worker.repository import PostgresRepository

CONSENT_TIMEOUT_SECONDS: int = 300
PROVISION_HTTP_TIMEOUT_SECONDS: int = 60
PROVISION_RESPONSE_BYTES: int = 1048576
CALLBACK_HEADER_BYTES: int = 8192
GMAIL_READONLY_SCOPE: str = "https://www.googleapis.com/auth/gmail.readonly"
DRIVE_METADATA_SCOPE: str = "https://www.googleapis.com/auth/drive.metadata.readonly"
DOCS_READONLY_SCOPE: str = "https://www.googleapis.com/auth/documents.readonly"
READONLY_SCOPES: frozenset[str] = frozenset((GMAIL_READONLY_SCOPE, DRIVE_METADATA_SCOPE, DOCS_READONLY_SCOPE))


class ProvisioningError(RuntimeError):
    """Report an administrative failure without credential or response content."""


class CredentialAdministrator(Protocol):
    def write(self, reference: str, values: Mapping[str, str], *, create_only: bool = False) -> None: ...


class VaultAdministration(Protocol):
    def get_credential(self, system: str) -> object: ...
    def set_system(self, system: str, *, secrets: dict[str, str]) -> object: ...


class VaultAdministrationFactory(Protocol):
    def __call__(self, vault_home: Path, *, interactive: bool = False) -> VaultAdministration: ...


def _secret_fields(config: CredentialsConfig, reference: str, values: Mapping[str, str]) -> dict[str, str]:
    mapping = config.references.get(reference)
    if mapping is None or set(values) != set(mapping.fields):
        raise ProvisioningError("Credential fields do not match the declared reference")
    result: dict[str, str] = {}
    for name, value in values.items():
        if not isinstance(value, str):
            raise ProvisioningError("Credential fields must contain strings")
        try:
            reject_placeholder(value)
        except ValueError:
            raise ProvisioningError("Credential value is invalid") from None
        result[name] = value
    return result


class ConfigCredentialAdministrator:
    """Replace one declared credential bundle in a private host configuration file."""

    def __init__(self, config: CredentialsConfig) -> None:
        self.config: CredentialsConfig = config

    def write(self, reference: str, values: Mapping[str, str], *, create_only: bool = False) -> None:
        validated = _secret_fields(self.config, reference, values)
        path = Path(self.config.config_file)
        parent = path.parent
        if not path.is_absolute() or parent.resolve() != parent:
            raise ProvisioningError("Credential path must use a direct absolute parent")
        try:
            metadata = parent.stat()
            if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
                raise ProvisioningError("Credential directory must have owner-only permissions")
            directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                lock = os.open("." + path.name + ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=directory)
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    self._replace(directory, path.name, reference, validated, create_only)
                finally:
                    os.close(lock)
            finally:
                os.close(directory)
        except ProvisioningError:
            raise
        except (OSError, ValueError, UnicodeError):
            raise ProvisioningError("Credential configuration update failed") from None

    def _replace(self, directory: int, filename: str, reference: str, values: dict[str, str], create_only: bool) -> None:
        payload: dict[str, object] = {}
        try:
            descriptor = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
        except FileNotFoundError:
            descriptor = None
        if descriptor is not None:
            with os.fdopen(descriptor, "r", encoding="utf-8") as stream:
                metadata = os.fstat(stream.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid() or metadata.st_mode & 0o077:
                    raise ProvisioningError("Credential configuration must have owner-only permissions")
                parsed: object = json.load(stream)
            if not isinstance(parsed, dict) or not all(isinstance(key, str) for key in parsed):
                raise ProvisioningError("Credential configuration is invalid")
            payload = cast(dict[str, object], parsed)
            if set(payload) - (set(self.config.references) | {"example_only"}):
                raise ProvisioningError("Credential configuration has undeclared references")
        if create_only and reference in payload:
            raise ProvisioningError("Token issuance requires a new credential reference")
        payload[reference] = values
        payload["example_only"] = False
        temporary = "." + filename + "." + secrets.token_hex(16)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass


class VaultCredentialAdministrator:
    """Use the supported vault write API without enrollment or key operations."""

    def __init__(self, config: CredentialsConfig) -> None:
        self.config: CredentialsConfig = config

    def write(self, reference: str, values: Mapping[str, str], *, create_only: bool = False) -> None:
        validated = _secret_fields(self.config, reference, values)
        mapping = self.config.references[reference]
        try:
            reject_placeholder(mapping.system)
            module = importlib.import_module("credstore")
            factory = cast(VaultAdministrationFactory, getattr(module, "Store"))
            directory = os.open(self.config.vault_home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(directory, fcntl.LOCK_EX)
                store = factory(Path(self.config.vault_home), interactive=False)
                if create_only:
                    try:
                        store.get_credential(mapping.system)
                    except Exception as error:
                        if not isinstance(error, module.CredentialError) or str(error) != f"unknown system {mapping.system!r}":
                            raise
                    else:
                        raise ProvisioningError("Token issuance requires a new vault system")
                store.set_system(mapping.system, secrets=validated)
            finally:
                os.close(directory)
        except ProvisioningError:
            raise
        except Exception:
            raise ProvisioningError("Vault administrative update failed") from None


def credential_administrator(config: CredentialsConfig) -> CredentialAdministrator:
    if config.provider == "config":
        return ConfigCredentialAdministrator(config)
    return VaultCredentialAdministrator(config)


@dataclass(frozen=True)
class TokenProvisioningResult:
    credential_reference: str
    token_digest: str


def generate_mcp_token(administrator: CredentialAdministrator, reference: str, token_bytes: int = 32) -> TokenProvisioningResult:
    if token_bytes < 32:
        raise ProvisioningError("MCP tokens require at least 32 random bytes")
    token = secrets.token_urlsafe(token_bytes)
    administrator.write(reference, {"token": token}, create_only=True)
    return TokenProvisioningResult(reference, hashlib.sha256(token.encode()).hexdigest())


@dataclass(frozen=True)
class GoogleConsentResult:
    account_id: str
    email: str
    credential_reference: str


@dataclass(frozen=True)
class GoogleConsentSession:
    state: str = field(repr=False)
    verifier: str = field(repr=False)

    @classmethod
    def create(cls) -> GoogleConsentSession:
        return cls(secrets.token_urlsafe(32), secrets.token_urlsafe(64))

    def authorization_url(self, config: GoogleConfig, account: GoogleAccountConfig, client_id: str, redirect_uri: str) -> str:
        _https_endpoint(config.oauth_authorize_url)
        _loopback_redirect(redirect_uri)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode("ascii")).digest()).decode().rstrip("=")
        return config.oauth_authorize_url + "?" + urlencode({
            "client_id": client_id, "redirect_uri": redirect_uri, "response_type": "code",
            "scope": " ".join(_account_scopes(config, account)), "state": self.state,
            "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline",
            "prompt": "consent", "login_hint": account.email,
        })

    def callback_code(self, request_target: str) -> str:
        parsed = urlsplit(request_target)
        if parsed.scheme or parsed.netloc or parsed.path != "/oauth/callback" or parsed.fragment:
            raise ProvisioningError("OAuth callback path is invalid")
        try:
            values = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
        except ValueError:
            raise ProvisioningError("OAuth callback is invalid") from None
        states = values.get("state", [])
        if len(states) != 1 or not hmac.compare_digest(states[0], self.state):
            raise ProvisioningError("OAuth callback state is invalid")
        if "error" in values:
            raise ProvisioningError("Google authorization was not granted")
        codes = values.get("code", [])
        if len(codes) != 1 or not codes[0] or len(codes[0]) > CALLBACK_HEADER_BYTES:
            raise ProvisioningError("OAuth callback code is invalid")
        return codes[0]


def _https_endpoint(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ProvisioningError("Google provisioning requires a direct HTTPS endpoint")


def _loopback_redirect(value: str) -> None:
    parsed = urlsplit(value)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.port is None or parsed.path != "/oauth/callback" or parsed.query or parsed.fragment:
        raise ProvisioningError("OAuth redirect must use the local loopback callback")


def _account_scopes(config: GoogleConfig, account: GoogleAccountConfig) -> tuple[str, ...]:
    required: list[str] = []
    if account.gmail_enabled:
        required.append(GMAIL_READONLY_SCOPE)
    if account.docs_enabled:
        required.extend((DRIVE_METADATA_SCOPE, DOCS_READONLY_SCOPE))
    if not required or not set(required).issubset(config.scopes) or set(config.scopes) - READONLY_SCOPES:
        raise ProvisioningError("Google account requires the declared read-only scopes")
    return tuple(required)


async def _response_json(client: httpx.AsyncClient, method: str, endpoint: str, *,
                         data: Mapping[str, str] | None = None, headers: Mapping[str, str] | None = None,
                         params: Mapping[str, str] | None = None) -> dict[str, object]:
    _https_endpoint(endpoint)
    try:
        async with asyncio.timeout(PROVISION_HTTP_TIMEOUT_SECONDS):
            async with client.stream(method, endpoint, data=data, headers=headers, params=params, follow_redirects=False) as response:
                if response.status_code != 200:
                    raise ProvisioningError("Google provisioning request failed")
                content = bytearray()
                async for block in response.aiter_bytes():
                    if len(content) + len(block) > PROVISION_RESPONSE_BYTES:
                        raise ProvisioningError("Google provisioning response exceeds its limit")
                    content.extend(block)
        payload: object = json.loads(content)
        if not isinstance(payload, dict) or not all(isinstance(key, str) for key in payload):
            raise ProvisioningError("Google provisioning response is invalid")
        return cast(dict[str, object], payload)
    except (httpx.HTTPError, TimeoutError, ValueError):
        raise ProvisioningError("Google provisioning request failed") from None


async def complete_google_consent(config: GoogleConfig, account: GoogleAccountConfig,
                                  credentials: CredentialProvider, administrator: CredentialAdministrator,
                                  client_credential_ref: str, session: GoogleConsentSession,
                                  request_target: str, redirect_uri: str, client: httpx.AsyncClient) -> GoogleConsentResult:
    """Validate PKCE consent and account identity before storing a refresh token."""
    _loopback_redirect(redirect_uri)
    code = session.callback_code(request_target)
    scopes = _account_scopes(config, account)
    bundle = credentials.resolve(client_credential_ref)
    client_id, client_secret = bundle.get("client_id"), bundle.get("client_secret")
    response = await _response_json(client, "POST", config.oauth_token_url, data={
        "client_id": client_id, "client_secret": client_secret, "code": code,
        "code_verifier": session.verifier, "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    })
    access, refresh = response.get("access_token"), response.get("refresh_token")
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise ProvisioningError("Google consent did not provide offline authorization")
    if response.get("token_type", "Bearer") != "Bearer":
        raise ProvisioningError("Google token type is invalid")
    granted = response.get("scope")
    if granted is not None and (not isinstance(granted, str) or not set(scopes).issubset(granted.split()) or set(granted.split()) - READONLY_SCOPES):
        raise ProvisioningError("Google consent scopes do not match the read-only contract")
    headers = {"Authorization": "Bearer " + access}
    identities: list[object] = []
    if account.gmail_enabled:
        profile = await _response_json(client, "GET", config.gmail_base_url.rstrip("/") + "/users/me/profile", headers=headers)
        identities.append(profile.get("emailAddress"))
    if account.docs_enabled:
        profile = await _response_json(client, "GET", config.drive_base_url.rstrip("/") + "/about", headers=headers,
                                       params={"fields": "user(emailAddress)"})
        user = profile.get("user")
        identities.append(user.get("emailAddress") if isinstance(user, dict) else None)
    if not identities or any(not isinstance(identity, str) or identity.casefold() != account.email.casefold() for identity in identities):
        raise ProvisioningError("Google account identity does not match the configured account")
    await asyncio.to_thread(administrator.write, account.credential_ref, {
        "client_id": client_id, "client_secret": client_secret, "refresh_token": refresh,
    })
    return GoogleConsentResult(account.id, account.email, account.credential_ref)


async def _open_browser(url: str) -> None:
    if not await asyncio.to_thread(webbrowser.open, url):
        raise ProvisioningError("No local browser is available for Google consent")


async def provision_google_account(config: GoogleConfig, account: GoogleAccountConfig,
                                   credentials: CredentialProvider, administrator: CredentialAdministrator,
                                   client_credential_ref: str, *,
                                   authorize: Callable[[str], Awaitable[None]] = _open_browser,
                                   client: httpx.AsyncClient | None = None) -> GoogleConsentResult:
    """Accept consent only on an ephemeral IPv4 loopback listener."""
    session = GoogleConsentSession.create()
    completed: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    expected_host: str = ""

    async def callback(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        status = "400 Bad Request"
        try:
            async with asyncio.timeout(10):
                request = await reader.readuntil(b"\r\n\r\n")
                if len(request) > CALLBACK_HEADER_BYTES:
                    raise ProvisioningError("OAuth callback headers exceed their limit")
                lines = request.decode("ascii").split("\r\n")
                method, target, protocol = lines[0].split(" ")
                hosts = [line.partition(":")[2].strip() for line in lines[1:] if line.partition(":")[0].lower() == "host"]
                if method != "GET" or protocol != "HTTP/1.1" or hosts != [expected_host]:
                    raise ProvisioningError("OAuth callback request is invalid")
                session.callback_code(target)
                if not completed.done():
                    completed.set_result(target)
                    status = "200 OK"
        except (ProvisioningError, ValueError, UnicodeError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.write(("HTTP/1.1 " + status + "\r\nContent-Length: 0\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n").encode())
            try:
                await writer.drain()
            except ConnectionError:
                pass
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(callback, "127.0.0.1", 0, limit=CALLBACK_HEADER_BYTES)
    try:
        address = server.sockets[0].getsockname()
        expected_host = "127.0.0.1:" + str(address[1])
        redirect_uri = "http://" + expected_host + "/oauth/callback"
        client_id = credentials.resolve(client_credential_ref).get("client_id")
        async with asyncio.timeout(CONSENT_TIMEOUT_SECONDS):
            await authorize(session.authorization_url(config, account, client_id, redirect_uri))
            target = await completed
        if client is not None:
            return await complete_google_consent(config, account, credentials, administrator, client_credential_ref,
                                                  session, target, redirect_uri, client)
        async with httpx.AsyncClient(trust_env=False, timeout=PROVISION_HTTP_TIMEOUT_SECONDS) as owned_client:
            return await complete_google_consent(config, account, credentials, administrator, client_credential_ref,
                                                  session, target, redirect_uri, owned_client)
    except TimeoutError:
        raise ProvisioningError("Google consent timed out") from None
    finally:
        server.close()
        await server.wait_closed()


@dataclass(frozen=True)
class DatabaseProvisioningResult:
    schema: str
    application_role: str
    backup_role: str


def _identifier(value: str) -> str:
    if re.fullmatch(r"[a-z_][a-z0-9_]*", value) is None:
        raise ProvisioningError("Database administrative identifier is invalid")
    return '"' + value + '"'


async def bootstrap_database(config: AppConfig, credentials: CredentialProvider, admin_user: str,
                             admin_credential_ref: str, *, engine: AsyncEngine | None = None) -> DatabaseProvisioningResult:
    """Use a separate administrator to create restricted roles and the application schema."""
    database = config.database
    admin, app, backup, schema = (_identifier(value) for value in (admin_user, database.app_user, database.backup_user, database.schema_name))
    if len({admin, app, backup}) != 3 or admin_credential_ref in (database.credential_ref, database.backup_credential_ref):
        raise ProvisioningError("Database administration requires a separate role and credential reference")
    admin_password = credentials.resolve(admin_credential_ref).get("password")
    role_passwords = ((database.app_user, credentials.resolve(database.credential_ref).get("password")),
                      (database.backup_user, credentials.resolve(database.backup_credential_ref).get("password")))
    owned = engine is None
    connection_engine = engine or create_async_engine(URL.create("postgresql+asyncpg", username=admin_user, password=admin_password,
        host=database.host, port=database.port, database=database.name), hide_parameters=True)
    try:
        async with connection_engine.begin() as connection:
            administrator = await connection.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname=current_user"))
            if administrator.scalar_one_or_none() is not True:
                raise ProvisioningError("Database bootstrap requires the explicit administrative role")
            await connection.execute(text("SET LOCAL log_statement='none'"))
            await connection.execute(text("SET LOCAL log_parameter_max_length_on_error=0"))
            await connection.execute(text("SET LOCAL password_encryption='scram-sha-256'"))
            await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await connection.execute(text("""CREATE OR REPLACE FUNCTION pg_temp.rag_provision_role(role_name text, secret_value text)
                RETURNS void LANGUAGE plpgsql AS $body$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
                        EXECUTE format('CREATE ROLE %I NOLOGIN',role_name);
                    END IF;
                    EXECUTE format('ALTER ROLE %I LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',role_name,secret_value);
                END $body$"""))
            for role_name, password in role_passwords:
                previous = await connection.execute(text("SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR EXISTS(SELECT 1 FROM pg_auth_members m WHERE m.member=r.oid) OR EXISTS(SELECT 1 FROM pg_database d WHERE d.datdba=r.oid) OR EXISTS(SELECT 1 FROM pg_namespace n WHERE n.nspowner=r.oid) OR EXISTS(SELECT 1 FROM pg_class c WHERE c.relowner=r.oid) FROM pg_roles r WHERE rolname=:role"), {"role": role_name})
                if previous.scalar_one_or_none() is True:
                    raise ProvisioningError("Existing database role has privileges outside the application contract")
                await connection.execute(text("SELECT pg_temp.rag_provision_role(:role,:password)"), {"role": role_name, "password": password})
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
