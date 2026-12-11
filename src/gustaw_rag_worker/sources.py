"""Read source inventories and return durable cursor proposals."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import math
import os
import stat
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol, cast
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx
from pydantic import Field

from gustaw_rag_worker.config import GoogleAccountConfig, GoogleConfig, NextcloudConfig, RecordingConfig
from gustaw_rag_worker.contracts import DocsLocator, EvidenceLocator, MailLocator, OriginalReference, Record, SourceEvent, SourceKind, SourcePage
from gustaw_rag_worker.credentials import Secrets


@dataclass(frozen=True)
class ExtractedEvidence:
    text: str
    locator: EvidenceLocator


@dataclass(frozen=True)
class FetchedDocument:
    content: bytes
    media_type: str
    extracted_text: str = ""
    evidence: tuple[ExtractedEvidence, ...] = ()
    warnings: tuple[str, ...] = ()


class SourceConnector(Protocol):
    source_id: str
    account_id: str

    async def scan(self, cursor: str | None) -> SourcePage: ...
    async def fetch(self, event: SourceEvent) -> FetchedDocument: ...


class SourceError(RuntimeError):
    def __init__(self, code: str, *, retryable: bool = False, retry_after_seconds: float | None = None) -> None:
        self.retry_after_seconds: float | None = retry_after_seconds
        self.code: str = code
        self.retryable: bool = retryable
        super().__init__(code)


class _Entry(Record):
    revision: str
    path: str
    name: str
    modified: str = "1970-01-01T00:00:00+00:00"
    missing: int = 0


class _Candidate(Record):
    signature: str
    since: float


class _Cursor(Record):
    source: str
    generation: int = 0
    phase: Literal["idle", "inventory", "history", "changes"] = "idle"
    token: str | None = None
    marker: str | None = None
    entries: dict[str, _Entry] = Field(default_factory=dict)
    candidates: dict[str, _Candidate] = Field(default_factory=dict)
    pending: tuple[str, ...] = ()
    seen: tuple[str, ...] = ()
    scope: int = 0
    markers: dict[str, str] = Field(default_factory=dict)
    last_reconcile: float = 0.0
    reconciling: bool = False


def _mapping(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise SourceError("invalid_source_response")
    return cast(dict[str, object], value)


def _items(value: object) -> list[object]:
    if not isinstance(value, list):
        raise SourceError("invalid_source_response")
    return cast(list[object], value)


def _string(value: object, default: str | None = None) -> str:
    if isinstance(value, str):
        return value
    if default is not None:
        return default
    raise SourceError("invalid_source_response")


def _json(content: bytes) -> dict[str, object]:
    try:
        value: object = json.loads(content)
        return _mapping(value)
    except (ValueError, UnicodeError):
        raise SourceError("invalid_source_response") from None


def _encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _modified(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo is not None else result.replace(tzinfo=timezone.utc)
    except ValueError:
        return datetime(1970, 1, 1, tzinfo=timezone.utc)


class _Inventory:
    def __init__(self, source_id: str, account_id: str, kind: SourceKind, missing_scans: int) -> None:
        if missing_scans < 2:
            raise ValueError("At least two complete inventories are required")
        self.source_id: str = source_id
        self.account_id: str = account_id
        self.kind: SourceKind = kind
        self._missing_scans: int = missing_scans

    def _state(self, cursor: str | None) -> _Cursor:
        state = _Cursor(source=self.source_id) if cursor is None else _Cursor.model_validate_json(cursor)
        if state.source != self.source_id:
            raise SourceError("wrong_source_cursor")
        return state

    def _event(self, state: _Cursor, native_id: str, entry: _Entry, action: Literal["upsert", "delete", "deny"]) -> tuple[_Cursor, SourceEvent]:
        generation = state.generation + 1
        reference = OriginalReference(kind=self.kind, account_id=self.account_id, native_id=native_id,
                                      display_name=entry.name, uri_or_path=entry.path,
                                      availability="deleted" if action == "delete" else "denied" if action == "deny" else "available")
        # Source timestamps make a replay independent from the process clock.
        observed = _modified(entry.modified)
        key = hashlib.sha256(_encoded([self.source_id, self.account_id, native_id, entry.model_dump(), action, generation])).hexdigest()
        event = SourceEvent(source_id=self.source_id, account_id=self.account_id, kind=self.kind,
                            event_key=key, native_id=native_id, action=action, revision=entry.revision,
                            observed_at=observed, source_generation=generation, original_reference=reference)
        return state.model_copy(update={"generation": generation}), event

    def _observe(self, state: _Cursor, native_id: str, entry: _Entry, events: list[SourceEvent]) -> _Cursor:
        prior = state.entries.get(native_id)
        entries = dict(state.entries)
        entries[native_id] = entry
        state = state.model_copy(update={"entries": entries, "seen": tuple(dict.fromkeys((*state.seen, native_id))) if state.reconciling or self.kind in (SourceKind.AUDIO, SourceKind.PHOTO) else ()})
        if prior is None or (prior.revision, prior.path, prior.name) != (entry.revision, entry.path, entry.name):
            state, event = self._event(state, native_id, entry, "upsert")
            events.append(event)
        return state

    def _remove(self, state: _Cursor, native_id: str, events: list[SourceEvent], action: Literal["delete", "deny"] = "delete") -> _Cursor:
        prior = state.entries.get(native_id)
        if prior is not None:
            state, event = self._event(state, native_id, prior, action)
            events.append(event)
            entries = dict(state.entries)
            entries.pop(native_id)
            state = state.model_copy(update={"entries": entries})
        return state

    def _finish(self, state: _Cursor, events: list[SourceEvent]) -> _Cursor:
        for native_id, entry in tuple(state.entries.items()):
            if native_id in state.seen:
                continue
            absent = entry.missing + 1
            if absent >= self._missing_scans:
                state = self._remove(state, native_id, events)
            else:
                entries = dict(state.entries)
                entries[native_id] = entry.model_copy(update={"missing": absent})
                state = state.model_copy(update={"entries": entries})
        return state.model_copy(update={"seen": ()})

    def _page(self, old: str | None, state: _Cursor, events: list[SourceEvent], complete: bool) -> SourcePage:
        return SourcePage(source_id=self.source_id, account_id=self.account_id, events=tuple(events),
                          expected_cursor=old, next_cursor=state.model_dump_json(), complete=complete)

    def _check_event(self, event: SourceEvent) -> None:
        if event.source_id != self.source_id or event.account_id != self.account_id or event.action != "upsert":
            raise SourceError("invalid_fetch_event")


class LocalRecordingConnector(_Inventory):
    def __init__(self, config: RecordingConfig, *, stable_seconds: int, max_bytes: int,
                 missing_scans: int, clock: Callable[[], float] = time.time) -> None:
        super().__init__(config.id, config.id, SourceKind.AUDIO, missing_scans)
        self._root: Path = Path(config.root)
        if not self._root.is_absolute() or self._root.resolve() != self._root:
            raise SourceError("unsafe_source_path")
        self._extensions: tuple[str, ...] = tuple("." + value.lower().lstrip(".") for value in config.extensions)
        self._stable_seconds: int = stable_seconds
        self._max_bytes: int = max_bytes
        self._clock: Callable[[], float] = clock

    async def scan(self, cursor: str | None) -> SourcePage:
        return await asyncio.to_thread(self._scan, cursor)

    def _scan(self, cursor: str | None) -> SourcePage:
        state = self._state(cursor).model_copy(update={"seen": ()})
        if not self._root.is_dir() or self._root.is_symlink():
            raise SourceError("recording_root_unavailable", retryable=True)
        events: list[SourceEvent] = []
        candidates: dict[str, _Candidate] = {}
        now = self._clock()
        def walk_error(error: OSError) -> None:
            raise SourceError("incomplete_recording_inventory", retryable=True) from error
        for directory, directories, files in os.walk(self._root, followlinks=False, onerror=walk_error):
            directories[:] = sorted(name for name in directories if not (Path(directory) / name).is_symlink())
            for name in sorted(files):
                path = Path(directory) / name
                if path.suffix.lower() not in self._extensions or path.is_symlink():
                    continue
                metadata = path.stat(follow_symlinks=False)
                if not stat.S_ISREG(metadata.st_mode):
                    continue
                native_id = path.relative_to(self._root).as_posix()
                signature = f"{metadata.st_dev}:{metadata.st_ino}:{metadata.st_size}:{metadata.st_mtime_ns}"
                prior = state.candidates.get(native_id)
                candidate = prior if prior is not None and prior.signature == signature else _Candidate(signature=signature, since=now)
                candidates[native_id] = candidate
                state = state.model_copy(update={"seen": (*state.seen, native_id)})
                if now - candidate.since < self._stable_seconds:
                    continue
                entry = _Entry(revision=signature, path=str(path), name=name,
                               modified=datetime.fromtimestamp(metadata.st_mtime, timezone.utc).isoformat())
                state = self._observe(state, native_id, entry, events)
        state = self._finish(state, events).model_copy(update={"candidates": candidates})
        return self._page(cursor, state, events, True)

    async def fetch(self, event: SourceEvent) -> FetchedDocument:
        self._check_event(event)
        return await asyncio.to_thread(self._fetch, event)

    def _fetch(self, event: SourceEvent) -> FetchedDocument:
        relative = PurePosixPath(event.native_id)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise SourceError("unsafe_source_path")
        # Open each component relative to its parent. O_NOFOLLOW closes replacement races.
        descriptor = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in relative.parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            file_descriptor = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=descriptor)
            with os.fdopen(file_descriptor, "rb") as stream:
                before = os.fstat(stream.fileno())
                signature = f"{before.st_dev}:{before.st_ino}:{before.st_size}:{before.st_mtime_ns}"
                if not stat.S_ISREG(before.st_mode) or signature != event.revision:
                    raise SourceError("source_changed", retryable=True)
                if before.st_size > self._max_bytes:
                    raise SourceError("source_too_large")
                content = stream.read(self._max_bytes + 1)
                hashlib.sha256(content).hexdigest()
                after = os.fstat(stream.fileno())
                if len(content) > self._max_bytes:
                    raise SourceError("source_too_large")
                if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise SourceError("source_changed", retryable=True)
        finally:
            os.close(descriptor)
        return FetchedDocument(content, mimetypes.guess_type(relative.name)[0] or "application/octet-stream")


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds) if math.isfinite(seconds) else None
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return None


async def _request(client: httpx.AsyncClient, method: str, url: str, *, max_bytes: int,
                   headers: Mapping[str, str] | None = None, params: Mapping[str, str] | None = None,
                   content: bytes | None = None, data: Mapping[str, str] | None = None,
                   auth: httpx.BasicAuth | None = None) -> tuple[bytes, httpx.Headers]:
    try:
        # Bound the whole response, including a peer that sends one byte per read deadline.
        async with asyncio.timeout(client.timeout.read if client.timeout.read is not None else 60.0):
            return await _stream_request(client, method, url, max_bytes=max_bytes, headers=headers, params=params,
                                         content=content, data=data, auth=auth)
    except (httpx.HTTPError, TimeoutError):
        raise SourceError("source_network_error", retryable=True) from None


async def _stream_request(client: httpx.AsyncClient, method: str, url: str, *, max_bytes: int,
                          headers: Mapping[str, str] | None, params: Mapping[str, str] | None,
                          content: bytes | None, data: Mapping[str, str] | None,
                          auth: httpx.BasicAuth | None) -> tuple[bytes, httpx.Headers]:
    try:
        async with client.stream(method, url, headers=headers, params=params, content=content, data=data,
                                 auth=auth, follow_redirects=False) as response:
            if response.status_code in (401, 403):
                raise SourceError("source_access_denied")
            if response.status_code == 404:
                raise SourceError("source_not_found")
            if response.status_code in (409, 412):
                raise SourceError("source_changed", retryable=True)
            if response.status_code == 410:
                raise SourceError("source_cursor_expired")
            if response.status_code >= 400 or response.is_redirect:
                raise SourceError("source_http_error", retryable=response.status_code == 429 or response.status_code >= 500,
                                  retry_after_seconds=_retry_after(response.headers.get("retry-after")))
            if response.headers.get("content-length", "").isdigit() and int(response.headers["content-length"]) > max_bytes:
                raise SourceError("source_too_large")
            output = bytearray()
            async for chunk in response.aiter_bytes():
                output.extend(chunk)
                if len(output) > max_bytes:
                    raise SourceError("source_too_large")
            return bytes(output), response.headers
    except httpx.HTTPError:
        raise SourceError("source_network_error", retryable=True) from None


class NextcloudWebDAVConnector(_Inventory):
    def __init__(self, config: NextcloudConfig, client: httpx.AsyncClient, secrets: Secrets, *,
                 max_bytes: int, missing_scans: int, source_id: str = "nextcloud", account_id: str = "nextcloud") -> None:
        super().__init__(source_id, account_id, SourceKind.PHOTO, missing_scans)
        self._config: NextcloudConfig = config
        self._client: httpx.AsyncClient = client
        self._secrets: Secrets = secrets
        self._max_bytes: int = max_bytes
        self._root: str = config.base_url.rstrip("/") + "/" + config.webdav_root.strip("/") + "/"
        self._safe_url(self._root)
        self._folders: tuple[str, ...] = tuple(self._safe_url(urljoin(self._root, quote(folder.strip("/"), safe="/") + "/")) for folder in config.folders)

    def _safe_url(self, value: str) -> str:
        parsed = urlsplit(value)
        root = urlsplit(self._root)
        path = unquote(parsed.path)
        if parsed.scheme != "https" or (parsed.scheme, parsed.netloc) != (root.scheme, root.netloc) or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise SourceError("unsafe_source_url")
        if ".." in PurePosixPath(path).parts or "\\" in path or not path.startswith(unquote(root.path)):
            raise SourceError("unsafe_source_url")
        return value

    async def _read(self, method: str, url: str, headers: Mapping[str, str] | None = None,
                    content: bytes | None = None) -> tuple[bytes, httpx.Headers]:
        self._safe_url(url)
        auth = httpx.BasicAuth(self._secrets.get_secret(name=self._config.username_secret),
                               self._secrets.get_secret(name=self._config.app_password_secret))
        return await _request(self._client, method, url, max_bytes=self._max_bytes, auth=auth, headers=headers, content=content)

    async def scan(self, cursor: str | None) -> SourcePage:
        state = self._state(cursor)
        if not state.pending:
            state = state.model_copy(update={"pending": self._folders, "seen": ()})
        if not state.pending:
            raise SourceError("empty_source_scope")
        url, *remaining = state.pending
        payload = b'<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns"><d:prop><d:resourcetype/><d:getetag/><d:getlastmodified/><oc:fileid/></d:prop></d:propfind>'
        content, _ = await self._read("PROPFIND", url, {"Depth": "1", "Content-Type": "application/xml"}, payload)
        if b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
            raise SourceError("unsafe_source_xml")
        try:
            xml = ET.fromstring(content)
        except ET.ParseError:
            raise SourceError("invalid_source_response") from None
        events: list[SourceEvent] = []
        pending = list(remaining)
        for item in xml.findall("{DAV:}response"):
            href = item.findtext("{DAV:}href")
            if href is None:
                raise SourceError("invalid_source_response")
            item_url = self._safe_url(urljoin(self._root, href))
            if item_url.rstrip("/") == url.rstrip("/"):
                continue
            current_path = unquote(urlsplit(url).path).rstrip("/")
            item_path = unquote(urlsplit(item_url).path).rstrip("/")
            if str(PurePosixPath(item_path).parent) != current_path:
                raise SourceError("unsafe_webdav_inventory_path")
            propstats = item.findall("{DAV:}propstat")
            properties = next((part.find("{DAV:}prop") for part in propstats if " 200 " in (part.findtext("{DAV:}status") or "")), None)
            if properties is None:
                raise SourceError("incomplete_webdav_inventory", retryable=True)
            if properties.find("{DAV:}resourcetype/{DAV:}collection") is not None:
                if item_url not in pending:
                    pending.append(item_url)
                continue
            name = unquote(urlsplit(item_url).path.rsplit("/", 1)[-1])
            if Path(name).suffix.lower().lstrip(".") not in tuple(value.lower().lstrip(".") for value in self._config.extensions):
                continue
            file_id = properties.findtext("{http://owncloud.org/ns}fileid")
            if not file_id:
                raise SourceError("webdav_stable_id_unavailable")
            etag = properties.findtext("{DAV:}getetag")
            if not etag:
                raise SourceError("webdav_revision_unavailable")
            entry = _Entry(revision=etag, path=item_url, name=name)
            state = self._observe(state, file_id, entry, events)
        state = state.model_copy(update={"pending": tuple(pending)})
        complete = not pending
        if complete:
            state = self._finish(state, events)
        return self._page(cursor, state, events, complete)

    async def fetch(self, event: SourceEvent) -> FetchedDocument:
        self._check_event(event)
        content, headers = await self._read("GET", event.original_reference.uri_or_path, {"If-Match": event.revision})
        if headers.get("etag") != event.revision:
            raise SourceError("source_changed", retryable=True)
        return FetchedDocument(content, headers.get("content-type", "application/octet-stream").split(";")[0])


class GoogleOAuth:
    """Keep access tokens in memory for one configured account."""
    def __init__(self, client: httpx.AsyncClient, secrets: Secrets, account: GoogleAccountConfig,
                 config: GoogleConfig, *, max_bytes: int, clock: Callable[[], float] = time.time) -> None:
        self._client: httpx.AsyncClient = client
        self._secrets: Secrets = secrets
        self._account: GoogleAccountConfig = account
        self.account_id: str = account.id
        self._config: GoogleConfig = config
        self._max_bytes: int = max_bytes
        self._clock: Callable[[], float] = clock
        endpoint = urlsplit(config.oauth_token_url)
        if endpoint.scheme != "https" or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            raise SourceError("unsafe_oauth_endpoint")
        self._token: str = ""
        self._expiry: float = 0.0
        self._blocked: bool = False
        self._lock: asyncio.Lock = asyncio.Lock()

    async def _access_token(self) -> str:
        async with self._lock:
            if self._blocked:
                raise SourceError("blocked_authorization")
            if self._token and self._clock() < self._expiry:
                return self._token
            account = self._account
            try:
                content, _ = await _request(self._client, "POST", self._config.oauth_token_url, max_bytes=self._max_bytes,
                    data={"grant_type": "refresh_token", "client_id": self._secrets.get_secret(name=account.client_id_secret),
                          "client_secret": self._secrets.get_secret(name=account.client_secret_secret),
                          "refresh_token": self._secrets.get_secret(name=account.refresh_token_secret)})
            except SourceError as error:
                if error.code == "source_access_denied" or (error.code == "source_http_error" and not error.retryable):
                    self._blocked = True
                    raise SourceError("blocked_authorization") from None
                raise
            payload = _json(content)
            if "refresh_token" in payload:
                self._blocked = True
                raise SourceError("refresh_token_update_required")
            token = _string(payload.get("access_token"))
            expires = payload.get("expires_in")
            if not isinstance(expires, int) or expires <= 0 or not token:
                raise SourceError("invalid_oauth_response")
            self._token = token
            self._expiry = self._clock() + max(0, expires - 60)
            return token

    async def get(self, url: str, params: Mapping[str, str] | None = None) -> dict[str, object]:
        endpoint = urlsplit(url)
        allowed = [urlsplit(value) for value in (self._config.gmail_base_url, self._config.drive_base_url, self._config.docs_base_url)]
        if endpoint.scheme != "https" or not any(endpoint.netloc == value.netloc and endpoint.path.startswith(value.path.rstrip("/") + "/") for value in allowed):
            raise SourceError("unsafe_source_url")
        token = await self._access_token()
        content, _ = await _request(self._client, "GET", url, params=params, max_bytes=self._max_bytes,
                                    headers={"Authorization": f"Bearer {token}"})
        return _json(content)


class _GoogleSource(_Inventory):
    def __init__(self, account: GoogleAccountConfig, config: GoogleConfig, oauth: GoogleOAuth,
                 kind: SourceKind, *, max_bytes: int, missing_scans: int,
                 reconcile_seconds: int = 86400, clock: Callable[[], float] = time.time) -> None:
        super().__init__(f"{kind.value}:{account.id}", account.id, kind, missing_scans)
        self._account: GoogleAccountConfig = account
        self.account_id: str = account.id
        self._config: GoogleConfig = config
        self._oauth: GoogleOAuth = oauth
        if oauth.account_id != account.id:
            raise SourceError("oauth_account_mismatch")
        self._max_bytes: int = max_bytes
        self._reconcile_seconds: int = reconcile_seconds
        self._clock: Callable[[], float] = clock

    async def _verify_identity(self) -> None:
        profile = await self._oauth.get(self._config.gmail_base_url.rstrip("/") + "/users/me/profile")
        if _string(profile.get("emailAddress")).casefold() != self._account.email.casefold():
            raise SourceError("oauth_account_mismatch")


class GmailConnector(_GoogleSource):
    def __init__(self, account: GoogleAccountConfig, config: GoogleConfig, oauth: GoogleOAuth, *, max_bytes: int,
                 missing_scans: int, reconcile_seconds: int = 86400, clock: Callable[[], float] = time.time) -> None:
        super().__init__(account, config, oauth, SourceKind.MAIL, max_bytes=max_bytes, missing_scans=missing_scans,
                         reconcile_seconds=reconcile_seconds, clock=clock)
        if account.gmail_query.strip() not in ("", "-in:trash -in:spam"):
            raise SourceError("unsupported_incremental_gmail_query")
        self._base: str = config.gmail_base_url.rstrip("/") + "/users/me"

    def _entry(self, message: dict[str, object]) -> _Entry:
        native_id = _string(message.get("id"))
        payload = _mapping(message.get("payload", {}))
        headers = {_string(_mapping(item).get("name")).lower(): _string(_mapping(item).get("value")) for item in _items(payload.get("headers", []))}
        modified = datetime(1970, 1, 1, tzinfo=timezone.utc)
        date = message.get("internalDate")
        if isinstance(date, str) and date.isdigit():
            modified = datetime.fromtimestamp(int(date) / 1000, timezone.utc)
        return _Entry(revision=_string(message.get("historyId")),
                      path=f"https://mail.google.com/mail/u/?authuser={quote(self._account.email)}#all/{quote(native_id)}",
                      name=headers.get("subject", native_id), modified=modified.isoformat())

    async def _message(self, native_id: str) -> dict[str, object]:
        return await self._oauth.get(self._base + "/messages/" + quote(native_id, safe=""), {"format": "full"})

    async def scan(self, cursor: str | None) -> SourcePage:
        state = self._state(cursor)
        if state.phase == "idle" or (state.phase == "history" and self._clock() - state.last_reconcile >= self._reconcile_seconds):
            profile = await self._oauth.get(self._base + "/profile")
            if _string(profile.get("emailAddress")).casefold() != self._account.email.casefold():
                raise SourceError("oauth_account_mismatch")
            state = state.model_copy(update={"phase": "inventory", "marker": _string(profile.get("historyId")), "token": None,
                                             "seen": (), "last_reconcile": self._clock(), "reconciling": True})
        events: list[SourceEvent] = []
        if state.phase == "inventory":
            params = {"maxResults": "100", "q": self._account.gmail_query, "includeSpamTrash": "false"}
            if state.token:
                params["pageToken"] = state.token
            response = await self._oauth.get(self._base + "/messages", params)
            for item in _items(response.get("messages", [])):
                native_id = _string(_mapping(item).get("id"))
                try:
                    message = await self._message(native_id)
                except SourceError as error:
                    if error.code == "source_not_found":
                        continue
                    raise
                labels = _items(message.get("labelIds", []))
                if "TRASH" not in labels and "SPAM" not in labels:
                    state = self._observe(state, native_id, self._entry(message), events)
            token = response.get("nextPageToken")
            if token is not None:
                state = state.model_copy(update={"token": _string(token)})
            else:
                state = state.model_copy(update={"phase": "history", "token": None})
            return self._page(cursor, state, events, False)
        params = {"startHistoryId": state.marker or "", "maxResults": "100"}
        if state.token:
            params["pageToken"] = state.token
        try:
            response = await self._oauth.get(self._base + "/history", params)
        except SourceError as error:
            if error.code not in ("source_not_found", "source_cursor_expired"):
                raise
            # A failed marker starts a new inventory without interpreting absence.
            state = state.model_copy(update={"phase": "idle", "seen": (), "token": None})
            return self._page(cursor, state, [], False)
        changes: dict[str, bool] = {}
        for history in _items(response.get("history", [])):
            item = _mapping(history)
            for field in ("messagesAdded", "labelsAdded", "labelsRemoved", "messagesDeleted"):
                for change in _items(item.get(field, [])):
                    message = _mapping(_mapping(change).get("message"))
                    changes[_string(message.get("id"))] = field == "messagesDeleted"
        for native_id, deleted in changes.items():
            if deleted:
                state = self._remove(state, native_id, events)
                continue
            try:
                message = await self._message(native_id)
            except SourceError as error:
                if error.code == "source_not_found":
                    state = self._remove(state, native_id, events)
                    continue
                raise
            labels = _items(message.get("labelIds", []))
            if "TRASH" in labels or "SPAM" in labels:
                state = self._remove(state, native_id, events)
            else:
                state = self._observe(state, native_id, self._entry(message), events)
        token = response.get("nextPageToken")
        complete = token is None
        if complete:
            if state.reconciling:
                state = self._finish(state, events).model_copy(update={"reconciling": False})
            state = state.model_copy(update={"token": None, "marker": _string(response.get("historyId"))})
        else:
            state = state.model_copy(update={"token": _string(token)})
        return self._page(cursor, state, events, complete)

    async def fetch(self, event: SourceEvent) -> FetchedDocument:
        self._check_event(event)
        message = await self._message(event.native_id)
        if _string(message.get("historyId")) != event.revision:
            raise SourceError("source_changed", retryable=True)
        labels = _items(message.get("labelIds", []))
        if "TRASH" in labels or "SPAM" in labels:
            raise SourceError("source_access_denied")
        return extract_mail(message, self._max_bytes)


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._blocked: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "iframe", "object"):
            self._blocked += 1
        if tag in ("p", "br", "div", "li") and not self._blocked:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "iframe", "object") and self._blocked:
            self._blocked -= 1

    def handle_data(self, data: str) -> None:
        if not self._blocked:
            self.parts.append(data)


def extract_mail(message: dict[str, object], max_bytes: int) -> FetchedDocument:
    payload = _mapping(message.get("payload", {}))
    warnings: list[str] = []
    def visit(part: dict[str, object], depth: int) -> list[ExtractedEvidence]:
        if depth > 64:
            raise SourceError("mime_depth_limit")
        name = _string(part.get("filename"), "")
        mime = _string(part.get("mimeType"), "application/octet-stream")
        body = _mapping(part.get("body", {}))
        if name or mime not in ("text/plain", "text/html") and not mime.startswith("multipart/"):
            warnings.append("attachment_metadata_only")
            return []
        children = _items(part.get("parts", []))
        if children:
            output: list[ExtractedEvidence] = []
            if mime == "multipart/alternative":
                plain = [child for child in children if _string(_mapping(child).get("mimeType"), "") == "text/plain"]
                if plain:
                    children = plain[:1]
            for child in children:
                output.extend(visit(_mapping(child), depth + 1))
                if mime == "multipart/alternative" and output and _string(_mapping(child).get("mimeType"), "") == "text/plain":
                    return output
            return output
        data = body.get("data")
        if data is None:
            if body.get("attachmentId") is not None:
                warnings.append("body_attachment_unresolved")
            return []
        encoded = _string(data)
        if len(encoded) > max_bytes * 2:
            raise SourceError("source_too_large")
        try:
            decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
            content_type = Message()
            for header in _items(part.get("headers", [])):
                item = _mapping(header)
                if _string(item.get("name"), "").lower() == "content-type":
                    content_type["Content-Type"] = _string(item.get("value"))
            charset = content_type.get_content_charset() or "utf-8"
            try:
                text = decoded.decode(charset, errors="replace")
            except LookupError:
                text = decoded.decode("utf-8", errors="replace")
                warnings.append("mail_unknown_charset")
        except ValueError:
            raise SourceError("invalid_mime_body") from None
        if mime == "text/html":
            parser = _HTMLText()
            parser.feed(text)
            text = "".join(parser.parts).strip()
        return [ExtractedEvidence(text, MailLocator(body_part_id=_string(part.get("partId"), "0"), start=0, end=len(text)))] if text else []
    evidence = tuple(visit(payload, 0))
    text = "\n".join(item.text for item in evidence)
    allowed_headers = {"subject", "from", "to", "cc", "bcc", "date", "message-id", "reply-to", "in-reply-to", "references", "content-type", "content-disposition", "content-transfer-encoding"}
    def sanitize(value: dict[str, object]) -> dict[str, object]:
        result = dict(value)
        if "headers" in result:
            result["headers"] = [item for item in _items(result["headers"]) if _string(_mapping(item).get("name"), "").lower() in allowed_headers]
        mime = _string(result.get("mimeType"), "application/octet-stream")
        if _string(result.get("filename"), "") or (mime not in ("text/plain", "text/html") and not mime.startswith("multipart/")):
            attachment = _mapping(result.get("body", {}))
            result["body"] = {key: value for key, value in attachment.items() if key in ("size", "attachmentId")}
            result.pop("parts", None)
        elif "parts" in result:
            result["parts"] = [sanitize(_mapping(item)) for item in _items(result["parts"])]
        return result
    snapshot = dict(message)
    snapshot["payload"] = sanitize(payload)
    raw = _encoded(snapshot)
    if len(raw) > max_bytes or len(text.encode()) > max_bytes:
        raise SourceError("source_too_large")
    return FetchedDocument(raw, "application/vnd.google.gmail+json", text, evidence, tuple(dict.fromkeys(warnings)))


_DOCS_MIME: str = "application/vnd.google-apps.document"
_DRIVE_FIELDS: str = "id,name,mimeType,modifiedTime,version,trashed,parents,driveId,webViewLink"


class GoogleDocsConnector(_GoogleSource):
    def __init__(self, account: GoogleAccountConfig, config: GoogleConfig, oauth: GoogleOAuth, *, max_bytes: int,
                 missing_scans: int, reconcile_seconds: int = 86400, clock: Callable[[], float] = time.time) -> None:
        super().__init__(account, config, oauth, SourceKind.DOCS, max_bytes=max_bytes, missing_scans=missing_scans,
                         reconcile_seconds=reconcile_seconds, clock=clock)
        self._base: str = config.drive_base_url.rstrip("/")
        self._scopes: tuple[str, ...] = ("", *account.shared_drive_ids)

    def _scope_params(self, scope: str) -> dict[str, str]:
        params = {"supportsAllDrives": "true"}
        if scope:
            params.update({"driveId": scope, "includeItemsFromAllDrives": "true"})
        return params

    def _eligible(self, item: dict[str, object]) -> bool:
        if item.get("mimeType") != _DOCS_MIME or item.get("trashed") is True:
            return False
        drive = _string(item.get("driveId"), "")
        if drive and drive not in self._account.shared_drive_ids:
            return False
        parents = _items(item.get("parents", []))
        return not self._account.drive_folders or any(folder in parents for folder in self._account.drive_folders)

    def _entry(self, item: dict[str, object]) -> _Entry:
        native_id = _string(item.get("id"))
        return _Entry(revision=_string(item.get("version")), name=_string(item.get("name"), native_id),
                      path=f"https://docs.google.com/document/d/{quote(native_id, safe='')}/edit",
                      modified=_string(item.get("modifiedTime"), "1970-01-01T00:00:00+00:00"))

    async def _metadata(self, native_id: str) -> dict[str, object]:
        return await self._oauth.get(self._base + "/files/" + quote(native_id, safe=""),
                                     {"fields": _DRIVE_FIELDS, "supportsAllDrives": "true"})

    async def scan(self, cursor: str | None) -> SourcePage:
        state = self._state(cursor)
        if state.phase == "idle" or (state.phase == "changes" and self._clock() - state.last_reconcile >= self._reconcile_seconds):
            identity = await self._oauth.get(self._base + "/about", {"fields": "user(emailAddress)"})
            if _string(_mapping(identity.get("user")).get("emailAddress")).casefold() != self._account.email.casefold():
                raise SourceError("oauth_account_mismatch")
            markers: dict[str, str] = {}
            for scope in self._scopes:
                marker = await self._oauth.get(self._base + "/changes/startPageToken", self._scope_params(scope))
                markers[scope] = _string(marker.get("startPageToken"))
            state = state.model_copy(update={"phase": "inventory", "markers": markers, "scope": 0, "token": None,
                                             "seen": (), "last_reconcile": self._clock(), "reconciling": True})
        scope = self._scopes[state.scope]
        params = self._scope_params(scope)
        events: list[SourceEvent] = []
        if state.phase == "inventory":
            query = f"mimeType = '{_DOCS_MIME}' and trashed = false"
            if self._account.drive_folders:
                escaped = [folder.replace("\\", "\\\\").replace("'", "\\'") for folder in self._account.drive_folders]
                query += " and (" + " or ".join(f"'{folder}' in parents" for folder in escaped) + ")"
            params.update({"q": query, "pageSize": "100", "fields": "nextPageToken,incompleteSearch,files(" + _DRIVE_FIELDS + ")",
                           "corpora": "drive" if scope else "user", "includeItemsFromAllDrives": "true" if scope else "false"})
            if state.token:
                params["pageToken"] = state.token
            response = await self._oauth.get(self._base + "/files", params)
            if response.get("incompleteSearch") is True:
                raise SourceError("incomplete_drive_inventory", retryable=True)
            for raw in _items(response.get("files", [])):
                item = _mapping(raw)
                if self._eligible(item):
                    state = self._observe(state, _string(item.get("id")), self._entry(item), events)
            token = response.get("nextPageToken")
            if token is not None:
                state = state.model_copy(update={"token": _string(token)})
            elif state.scope + 1 < len(self._scopes):
                state = state.model_copy(update={"scope": state.scope + 1, "token": None})
            else:
                state = state.model_copy(update={"phase": "changes", "scope": 0, "token": None})
            return self._page(cursor, state, events, False)
        params.update({"pageToken": state.token or state.markers[scope], "pageSize": "100", "includeRemoved": "true",
                       "fields": "nextPageToken,newStartPageToken,changes(fileId,removed,file(" + _DRIVE_FIELDS + "))"})
        try:
            response = await self._oauth.get(self._base + "/changes", params)
        except SourceError as error:
            if error.code not in ("source_not_found", "source_cursor_expired"):
                raise
            state = state.model_copy(update={"phase": "idle", "seen": (), "token": None})
            return self._page(cursor, state, [], False)
        for raw in _items(response.get("changes", [])):
            change = _mapping(raw)
            native_id = _string(change.get("fileId"))
            if change.get("removed") is True:
                state = self._remove(state, native_id, events, "deny")
            else:
                item = _mapping(change.get("file"))
                if self._eligible(item):
                    state = self._observe(state, native_id, self._entry(item), events)
                else:
                    state = self._remove(state, native_id, events)
        token = response.get("nextPageToken")
        complete = False
        if token is not None:
            state = state.model_copy(update={"token": _string(token)})
        else:
            markers = dict(state.markers)
            markers[scope] = _string(response.get("newStartPageToken"))
            next_scope = state.scope + 1
            complete = next_scope >= len(self._scopes)
            state = state.model_copy(update={"markers": markers, "scope": 0 if complete else next_scope, "token": None})
            if complete and state.reconciling:
                state = self._finish(state, events).model_copy(update={"reconciling": False})
        return self._page(cursor, state, events, complete)

    async def fetch(self, event: SourceEvent) -> FetchedDocument:
        self._check_event(event)
        before = await self._metadata(event.native_id)
        if not self._eligible(before):
            raise SourceError("source_access_denied")
        if self._entry(before).revision != event.revision:
            raise SourceError("source_changed", retryable=True)
        document = await self._oauth.get(self._config.docs_base_url.rstrip("/") + "/documents/" + quote(event.native_id, safe=""),
                                         {"includeTabsContent": "true"})
        after = await self._metadata(event.native_id)
        if not self._eligible(after) or self._entry(after).revision != event.revision:
            raise SourceError("source_changed", retryable=True)
        return extract_docs(document, self._max_bytes)


def extract_docs(document: dict[str, object], max_bytes: int) -> FetchedDocument:
    evidence: list[ExtractedEvidence] = []
    warnings: list[str] = []
    def elements(content: list[object], tab_id: str, depth: int, segment_kind: Literal["body", "header", "footer", "footnote"], segment_id: str, headings: list[str]) -> None:
        if depth > 64:
            raise SourceError("docs_depth_limit")
        for raw in content:
            element = _mapping(raw)
            paragraph = element.get("paragraph")
            if isinstance(paragraph, dict):
                paragraph_mapping = _mapping(paragraph)
                style = _string(_mapping(paragraph_mapping.get("paragraphStyle", {})).get("namedStyleType"), "")
                if style.startswith("HEADING_") and style[-1:].isdigit():
                    level = int(style[-1])
                    title = "".join(_string(_mapping(_mapping(item).get("textRun", {})).get("content"), "")
                                    for item in _items(paragraph_mapping.get("elements", []))).strip()
                    if 1 <= level <= 6 and title:
                        del headings[level - 1:]
                        headings.append(title)
                for raw_run in _items(paragraph_mapping.get("elements", [])):
                    run = _mapping(raw_run)
                    text_run = run.get("textRun")
                    if isinstance(text_run, dict):
                        text = _string(_mapping(text_run).get("content"), "")
                        start, end = run.get("startIndex", 0), run.get("endIndex", 0)
                        if not isinstance(start, int) or not isinstance(end, int) or end < start:
                            raise SourceError("invalid_docs_position")
                        if text:
                            evidence.append(ExtractedEvidence(text, DocsLocator(tab_id=tab_id, start_index=start, end_index=end, segment_kind=segment_kind, segment_id=segment_id, heading_path=tuple(headings))))
                    elif any(key in run for key in ("inlineObjectElement", "person", "richLink", "footnoteReference")):
                        warnings.append("docs_embedded_content_unresolved")
            table = element.get("table")
            if isinstance(table, dict):
                for row in _items(_mapping(table).get("tableRows", [])):
                    for cell in _items(_mapping(row).get("tableCells", [])):
                        elements(_items(_mapping(cell).get("content", [])), tab_id, depth + 1, segment_kind, segment_id, headings)
            toc = element.get("tableOfContents")
            if isinstance(toc, dict):
                elements(_items(_mapping(toc).get("content", [])), tab_id, depth + 1, segment_kind, segment_id, headings)
    def body(value: dict[str, object], tab_id: str) -> None:
        elements(_items(_mapping(value.get("body", {})).get("content", [])), tab_id, 0, "body", "", [])
        sections: tuple[tuple[str, Literal["body", "header", "footer", "footnote"]], ...] = (
            ("headers", "header"), ("footers", "footer"), ("footnotes", "footnote"),
        )
        for field, kind in sections:
            for section_id, section in _mapping(value.get(field, {})).items():
                elements(_items(_mapping(section).get("content", [])), tab_id, 0, kind, section_id, [])
        if value.get("inlineObjects") or value.get("positionedObjects"):
            warnings.append("docs_embedded_content_unresolved")
    def tabs(values: list[object], depth: int) -> None:
        if depth > 64:
            raise SourceError("docs_depth_limit")
        for raw in values:
            tab = _mapping(raw)
            tab_id = _string(_mapping(tab.get("tabProperties")).get("tabId"))
            body(_mapping(tab.get("documentTab", {})), tab_id)
            tabs(_items(tab.get("childTabs", [])), depth + 1)
    raw = _encoded(document)
    if len(raw) > max_bytes:
        raise SourceError("source_too_large")
    if "tabs" in document:
        tabs(_items(document["tabs"]), 0)
    else:
        body(document, "")
        warnings.append("docs_legacy_single_tab")
    text = "".join(item.text for item in evidence)
    return FetchedDocument(raw, "application/vnd.google.docs+json", text, tuple(evidence), tuple(dict.fromkeys(warnings)))
