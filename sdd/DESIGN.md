# Design — gustaw_rag_worker

## 1. Overview

The worker indexes personal recordings, photos, mail, and documents in a local retrieval service.
Authenticated agents can retrieve evidence and find its original source.

## 2. Architectural drivers

- **Functional requirements:** The [SRS](SRS.md) defines source access, evidence extraction, publication, retrieval, and recovery.
- **Quality attributes:** The [QAS](QAS.md) defines the limits for freshness, search, authorization, recovery, evidence quality, and resource use.
- **Constraints:** The target host shares compute capacity with existing audio and model services.
- Sources can contain sensitive data and instructions. The worker treats source content as evidence.
- Model processing stays local unless the operator explicitly permits a cloud route.
- The worker uses one application image, configurable primary storage, and a separate backup disk.

## 3. System context (C4 level 1)

**System boundary:** The project contains the worker and its local retrieval service.
The users, source stores, external services, and backup disk are outside the boundary.

```mermaid
flowchart LR
    O[Operator] -->|local administration, container CLI| R
    A[Authorized agent] -->|retrieve evidence, MCP over HTTPS| R
    subgraph S[Project boundary]
        R[gustaw_rag_worker]
    end
    R -->|read recordings, filesystem| F[(Recording store)]
    R -->|read photos, WebDAV over HTTPS| N[Nextcloud AIO]
    R -->|read selected accounts, OAuth over HTTPS| G[Gmail, Drive and Docs]
    R -->|transcribe audio, multipart HTTP| T[Local audio service]
    R -->|request summaries, HTTPS and SSE| B[Agent Broker]
    B -->|run a session, provider API| C[OpenCode or Claude SDK]
    R -->|request text, session API| D[Optional direct OpenCode]
    D -->|request generation, model API| M[Local model or permitted cloud service]
    C -->|request generation, model API| M
    R -->|request local vision and embeddings, HTTP API| L[Local model services]
    R -->|write encrypted Borg archives, filesystem| U[(Backup disk)]
```

- **Operator:** Manages external services and grants source access.
- **Authorized agent:** Retrieves evidence and original source references.
- **gustaw_rag_worker:** Imports source data and serves authorized retrieval requests.
- **Recording store:** Supplies local recording files.
- **Nextcloud AIO:** Supplies photos through WebDAV.
- **Gmail, Drive and Docs:** Supply authorized mail, document metadata, and document text.
- **Local audio service:** Returns transcripts and speaker turns.
- **Agent Broker:** Routes summary requests through isolated sessions.
- **OpenCode or Claude SDK:** Runs sessions for the broker.
- **Optional direct OpenCode:** Accepts model requests through its session API.
- **Local model or permitted cloud service:** Generates output for the selected route.
- **Local model services:** Supply vision output and embeddings.
- **Backup disk:** Stores the encrypted archives.

A result identifies the original resource. The source system controls access to that resource.

## 4. Containers (C4 level 2)

```mermaid
flowchart TB
    A[Agent] -->|read evidence, MCP over HTTPS| G
    subgraph APP[Application container, Python]
        G[MCP gateway] -->|read, loopback HTTP| R[RAG service]
        W[Worker] -->|stage and publish, loopback HTTP| R
    end
    W -->|store originals and outputs, filesystem| F[(Immutable artifacts)]
    W -->|commit events and jobs, SQL| DB[(PostgreSQL and pgvector)]
    R -->|authorize and rank, SQL| DB
    W -->|fetch and extract, source and model APIs| E[External dependencies]
    R -->|embed queries, HTTP| E
    B[Backup container, common image] -->|export consistent snapshot, SQL| DB
    B -->|read pinned objects, filesystem| F
    B -->|write encrypted archives, Borg| USB[(Separate disk)]
```

- **Application container:** Runs the gateway, RAG service, and worker as separate processes.
- **PostgreSQL and pgvector:** Store jobs, authorization, source state, lexical indexes, and vectors.
- **Backup container:** Exports a consistent database snapshot and archives the referenced artifacts.
- **Immutable artifacts:** Store original captures and derived outputs.
- **Separate disk:** Holds the encrypted backup repository.

A supervisor stops the container if a required process exits unexpectedly.
Docker restarts the container. Database leases preserve unfinished work.

The backup container has no listener or model credentials. Only the backup role can access the backup repository.

## 5. Components (C4 level 3)

### 5.1 Application

```mermaid
flowchart LR
    S[Scheduler] -->|request source pages| C[Connectors]
    C -->|submit events and cursor| J[Job repository]
    J -->|lease work| P[Stage executor]
    P -->|normalize content| X[Extraction adapters]
    P -->|request validated output| M[Model router]
    P -->|persist immutable bytes| A[Artifact repository]
    P -->|submit complete version| R[RAG publisher]
    G[MCP gateway] -->|identify principal| Z[Authorization]
    Z -->|restrict partitions| Q[Retrieval engine]
    Q -->|embed query| E[Embedding adapter]
    Q -->|select authorized evidence| D[Database repository]
    K[Secrets proxy] -->|provide selected secrets| C
    K -->|provide route credentials| M
    K -->|provide TLS key| G
```

The scheduler polls sources fairly, reconciles inventories, and renews leases.
The stage executor saves immutable output before it marks a stage complete.
The model router enforces the content policy. The publisher activates a complete version.
The local CLI controls operation and maintenance.

### 5.2 Backup

The backup coordinator pairs a database snapshot with its immutable artifact manifest.
The coordinator pins each referenced artifact against garbage collection.
The Borg adapter encrypts archives, verifies them, applies retention, and reports backup status.
Section 9 describes backup and restore.

## 6. Interfaces

### 6.1 Container interfaces

#### MCP endpoint

The gateway serves MCP_PATH (`/mcp`) over Streamable HTTP at MCP_PUBLIC_URL (HTTPS on the target host, port 8443, path /mcp).
It negotiates the protocol with the SDK using MCP_PROTOCOL (`2025-11-25`).
POST supports initialization, notifications, `tools/list`, and `tools/call`.
GET returns the transport's method error when the gateway offers no event stream.
Responses use stateless JSON. A session identifier grants no access.

| Operation | Input | Result |
| --- | --- | --- |
| `search` | Query, optional source, account and date filters, optional limit, default SEARCH_LIMIT (10 results), maximum SEARCH_MAX_LIMIT (50 results), opaque cursor | Ranked excerpts, citations, next cursor, retrieval mode, freshness |
| `read_document` | Document ID, optional version, offset, length up to READ_MAX_CHARS (16000 characters) | Authorized text, summary, evidence locators, warnings |
| `get_source` | Document ID | Original URI or filename, account, revision, availability |
| `source_status` | Optional authorized source IDs | Last successful scan, lag, degraded stages |

The gateway requires a provisioned opaque bearer token on every request.
It uses a constant-time comparison and checks the principal, grants, revocation, and expiry under TOKEN_TTL (90 days).
Clients send the Authorization header and trust the local certificate authority.
The gateway provides no OAuth discovery or token issuance.
It rejects tokens in URLs and disables redirects and permissive CORS.

The gateway checks Host and Origin allowlists. Authenticated non-browser clients may omit Origin.
An unauthorized Origin receives HTTP forbidden.

Tool schemas reject unknown fields, oversized strings, invalid dates, and unsupported enum values.
Timestamps carry explicit UTC offsets. Client filters can only narrow server permissions.
Tools cannot import, delete, execute commands, or change configuration.
The public response for a denied ID matches the response for an absent ID.
Authentication fails at the transport before tool dispatch.

Tool errors contain a stable code, safe message, retry indicator, and opaque correlation ID.
Codes include `invalid_argument`, `not_found`, `dependency_unavailable`, and `stale_cursor`.
Exceeding MCP_REQUEST_RATE (60 requests/minute/principal) produces `rate_limited`.
Section 7 describes retrieval.

#### Internal RAG service

The service listens on RAG_BIND (`127.0.0.1:8081`) inside the application container.
The gateway or local CLI supplies the trusted principal context.
Database queries check authorization again. The worker can publish evidence but cannot create grants.

| Operation | Contract |
| --- | --- |
| `PUT /internal/versions/{version_id}` | Stage a manifest and validated chunks. Repeated staging has the same effect. |
| `POST /internal/versions/{version_id}/publish` | Replace the visible version atomically if its source generation remains current. |
| `POST /internal/documents/{document_id}/hide` | Apply an idempotent tombstone with the reason and source generation. |
| `POST /internal/search` | Accept a trusted principal, query, and bounded filters. Return SEARCH_LIMIT (10 results) by default, up to SEARCH_MAX_LIMIT (50 results). |
| `GET /internal/documents/{document_id}` | Authorize the read and return at most READ_MAX_CHARS (16000 characters). |
| `GET /internal/health` | Return local liveness and readiness without document content. |

The embedded local RAG service has a replaceable interface.
An external adapter must preserve publication, authorization, deletion, and citation behavior.
The worker rejects an incompatible adapter.

#### Local operator interface

The CLI provides redacted status, diagnostics, retry, pause, reindex, backup, restore, and principal administration.
It validates configuration offline and returns its fingerprint.
The operator can request one discovery and processing cycle or continuous service.
Destructive restore and purge operations require local confirmation.
A local administrator restricts existing database roles and creates DB_SCHEMA (`rag`) in DB_NAME (`gustaw_rag_worker`). Migration sets no password.

Principal registration requires a supplied token and explicit grants for registered sources.
It rejects tokens shorter than MCP_TOKEN_MIN_CHARACTERS (43 characters) and stores only a SHA-256 digest.
The operator revokes the old principal and registers the replacement when a token changes.
Only the operator makes tokens and distributes them through the respective secret stores.

Status distinguishes liveness from dependency readiness.
It reports queue depth, oldest pending job, source lag, dependency errors, token failures, disk space, and backup age.
The authorized source-status tool exposes only the permitted subset. It omits dependency addresses and secrets.
Optional source failures do not restart healthy services.
Structured logs contain source ID, job ID, stage, duration, retry state, and correlation ID.

Logs omit bodies, subjects, original filenames, tokens, and full dependency URLs.
The logger hashes source IDs where correlation permits it. Docker limits and rotates its log files.

### 6.2 Component interfaces

| Component | Interface | Used by |
| --- | --- | --- |
| Source connector | Inventory or change page, cursor proposal, revision-checked fetch | Scheduler, stage executor |
| Audio adapter | Transcript turns, speaker status, timestamps, warnings | Stage executor |
| Model adapters | Policy-checked summary, image description, embeddings | Stage executor, retrieval engine |
| Secrets proxy | Read a logical secret using one configured provider | Each process at startup |
| Job and artifact repositories | Durable page, fenced lease, immutable stage outputs | Scheduler, stage executor, backup |
| RAG publisher | Idempotent staging, conditional publication, tombstone | Stage executor |
| Backup coordinator | Export a database snapshot with artifact pins | Backup scheduler, operator |

#### Source connector

Recordings come from read-only roots. Walks at POLL_INTERVAL (300 s) may use filesystem events as additional hints.
Section 7 describes file stability, cursor commits, and incomplete inventories.

A dedicated read-only account uses an app password at NEXTCLOUD_URL (HTTPS URL of the AIO frontend).
The connector uses bounded-depth WebDAV `PROPFIND` and an ETag-checked `GET`.
It never reads the AIO database or managed data directory.
The identity is `oc:fileid`. A rename changes the locator, and an ETag indicates a revision.
The connector stores the WebDAV path and user-facing file link.

Without stable file IDs, it uses path identity and reports this limitation.

Gmail uses `users.getProfile`, `messages.list`, `messages.get`, and `history.list`.
The configured account and message ID identify each message.
The connector decodes MIME and prefers plain text or safely extracted HTML text.
It keeps the subject, participants, date, thread ID, RFC Message-ID, and attachment metadata.
It excludes attachment content, remote images, and linked content.
The browser link selects the account and opens the message in the all-mail view.

The connector also returns the account, Gmail ID, and RFC Message-ID.
The default filter excludes trash and spam. An empty filter is also supported.
History listing ignores mail search queries, so the connector applies the filter locally.

Drive uses `files.list`, `files.get`, `changes.getStartPageToken`, and `changes.list`.
Docs uses `documents.get` with `includeTabsContent=true`.
The connector imports readable native Docs within the account scope and excludes trashed files.
Shared drives require explicit drive IDs and the corresponding Drive parameters.
Drive file IDs identify documents across title changes.
The connector traverses all tabs, including child tabs, and keeps structural positions and tab IDs.

It returns the native document link with a tab locator where available.
It reports embedded images and unresolved content as extraction warnings.

Each Google account uses its own OAuth identity.
The selected project enables the Gmail, Drive, and Docs APIs.
Read-only scopes cover Gmail, Drive metadata for discovery, and Docs content for extraction.
The worker uses user authorization for consumer Gmail.
The operator obtains the client and offline refresh token outside the worker.

Native-app consent can use loopback and PKCE. The worker has no consent command or callback listener.
Access tokens stay in memory. The worker refreshes them before expiry.
The operator verifies consent configuration and token lifetime for the configured account.
A replacement refresh token blocks the account until the operator supplies it and restarts the worker.

An `invalid_grant` response blocks the account without repeated refresh attempts.

#### Audio adapter

The adapter sends multipart `POST /v1/audio/transcriptions` to AUDIO_URL (HTTP through the Docker host gateway, port 38445).
It requests `response_format=verbose_json` within AUDIO_TIMEOUT (14400 s).
The local service profile adds `speakers=diarize` and `preferences=background,quality`.
Generic OpenAI compatibility does not guarantee these extensions.
The adapter reads dialogue, speaker status, segment times, and warnings.
It verifies the upload limit, timestamp fields, and actual speaker turns with a known fixture.

The adapter normalizes long recordings into parts below AUDIO_PART_BYTES (24000000 bytes).
Adjacent parts share AUDIO_OVERLAP (2 s). Each segment retains its absolute time offset.
Without alignment evidence, the adapter prefixes labels with the part ID.
Labels identify speakers only inside one recording. They cannot establish personal identity.

Normalized parts are temporary. The original bytes remain unchanged.

The optional asynchronous service can lose a job after restart.
The adapter saves the remote ID, polls the job, and requeues the original after a confirmed missing job.
Repeated synchronous work also publishes idempotently.
An unavailable diarizer blocks complete publication with `blocked_capability`.
ALLOW_INCOMPLETE_DIARIZATION (`false`) controls incomplete publication with the warning `diarization_incomplete`.

#### Model adapters

The default summary route selects the dedicated local-only OpenCode agent BROKER_AGENT (`rag-local-example`).
BROKER_URL (HTTPS through the Docker host gateway, port 38443) serves the session API and event stream with Basic authentication.
The adapter creates an isolated session through `/agents/{agent}/sessions`.
It connects the event stream before it submits the command to `/commands`.
It saves session and command IDs and stores the validated final result before deleting the session.
The broker deduplicates only its last command.

The adapter checks session state and results after ambiguous delivery.

The shared broker account has privileged access. It does not isolate individual agents.
Production isolation uses a dedicated broker instance or gateway policy.
The summary model never receives the broker credential.
The optional adapter uses the OpenAPI session contract at OPENCODE_URL (HTTP through the Docker host gateway, port 4096).
The v1 adapter selects a model by provider and model ID.

Neither the broker routes nor an OpenAI chat endpoint define the direct OpenCode interface.
A route needs a verified contract and a working agent behind it.

When broker sessions cannot accept images, the worker sends normalized bytes to the OpenAI-compatible LM_STUDIO_URL (`http://192.0.2.18:1234/v1`).
It sends no URL for the model to fetch.
A fixture verifies the model can identify distinct objects and visible text.
A successful HTTP response alone does not establish image support.

The adapter calls `/api/embed` at OLLAMA_URL (HTTP through the Docker host gateway, port 11434) with truncation disabled.
It rejects non-finite values and vectors that do not match EMBEDDING_DIMENSIONS (768 dimensions).
The embedding profile identifies EMBEDDING_MODEL (`embeddinggemma`) by digest and records dimensions, tokenizer profile, and normalization policy.

Optional cloud routes use Cloudflare GLM or Claude through the broker.
MODEL_CLOUD_ALLOWED (`false`) controls disclosure of queries, source text, images, summaries, and diagnostics.
A cloud route also requires a positive daily request cap. Cloudflare uses CLOUD_REQUEST_CAP (0 requests/day).
The operator verifies the route availability, model identity, quota, and image support before use.
A failed local route cannot enable a cloud route.
Quota counters persist on the primary disk.

All agent sessions disable tools, shell, files, web access, and MCP calls.
The router rejects any route that cannot enforce this restriction.

#### Secrets proxy

Every process reads secrets through an unchanged copy of the secrets proxy.
The proxy selects one provider at process startup. Section 8 defines the configuration and secret inputs.
A missing, locked, or empty secret stops the affected process. Errors contain no secret value.
The provider never falls back to another provider.

The worker never creates, writes, generates, rotates, or stores a secret.

## 7. Key flows

### 7.1 Discovery and publication

```mermaid
sequenceDiagram
    participant S as Source
    participant W as Worker
    participant D as PostgreSQL
    participant M as Model service
    participant R as RAG publisher
    W->>S: Read inventory or change page
    W->>D: Commit events, jobs, and cursor
    W->>D: Claim job with lease and fence
    W->>S: Fetch stable revision
    W->>M: Extract or summarize within policy
    M-->>W: Structured output
    W->>W: Validate and persist immutable artifacts
    W->>R: Stage version and embeddings
    R->>D: Publish if generation and lease remain current
    W->>D: Complete the fenced job
```

Source polling requires no inbound webhook.
The repository commits identified events, jobs or explicit terminal exclusions, and their cursor together.
It rejects a cursor change if it cannot account for the entire page.
Unique event keys and upserts permit replay without duplicate work.
Extraction can finish after the cursor advances.

For Gmail, the connector records a history marker before inventory.
It reads subsequent history from that marker after inventory. An expired marker starts a full inventory.
For Drive, it records a start token before inventory, then processes changes from that token.
It commits each continuation with its events. Only the final committed page replaces the start token.

Recording size and modification time must remain stable for FILE_STABLE_WINDOW (60 s).
The connector hashes the final read and compares metadata before and after the read.
It rejects symbolic link traversal and retries changed files.
Nextcloud retries an ETag mismatch. Docs compares Drive metadata before and after extraction.
Reconciliation at RECONCILE_INTERVAL (86400 s) corrects missed edits.

An explicit deletion event confirms deletion. Otherwise, MISSING_SCANS (2 scans) must complete without the document.
An incomplete scan, missing root, or incorrect disk identity cannot remove unseen content.
A confirmed access denial hides the affected document immediately.
An authorization failure hides the account's collection.
A network error retains the last authorized snapshot and reports its age.
SOURCE_ACCESS_TTL (86400 s) limits visibility until a successful access check.

### 7.2 Jobs, extraction, and retries

The stages are discovery, fetch, extraction, summary, embedding, and publication.
Stage states include `pending`, `leased`, `retry_wait`, `blocked_capability`, `blocked_auth`, `dead_letter`, and `done`.
During a remote call, the worker renews JOB_LEASE (120 s) independently at LEASE_RENEW (30 s).
An expired holder cannot publish or complete a job.
After transient timeouts, quota errors, or server failures, exponential delays use BACKOFF_INITIAL (5 s), BACKOFF_MAX (900 s), and jitter.
A server's `Retry-After` delay can exceed BACKOFF_MAX (900 s).

JOB_ATTEMPTS (6 attempts) includes the initial attempt.
An exhausted retry budget, permanent schema error, or unsupported type leaves visible terminal work.
The operator can retry a job. Credential failures block the account and preserve its retry budget.

The scheduler shares WORKER_CONCURRENCY (2 jobs) among source queues and respects MODEL_CONCURRENCY (1 request) for model work.
QUEUE_HIGH_WATER (10000 jobs) limits discovery. The repository retains excess page events with their continuation cursor.
It admits them as space becomes available.
A recovering source can process jobs while its evidence stays hidden.
A complete fresh scan restores visibility in the transaction that commits its changes.

The worker normalizes supported photos and applies orientation correction before vision processing.
It disables external entities, network resolution, active HTML, and unsupported decoder formats.
SOURCE_MAX_BYTES (33554432 bytes) limits source objects, and SOURCE_MEMORY_CEILING (67108864 bytes) caps the configured buffer size.
The worker enforces IMAGE_MAX_PIXELS (40000000 pixels), process memory limits, and decoder deadlines on untrusted content.
A malformed input receives a redacted terminal error. Unrelated jobs continue.

A failed database connection stops publication and cursor commits. Durable jobs resume after reconnection.
A corrupt artifact quarantines its version until the worker restores or refetches the evidence.

The worker splits text at structural boundaries, then at the selected tokenizer limit.
It preserves transcript turns and their absolute time ranges where possible.
CHUNK_TOKENS (512 tokens) and CHUNK_OVERLAP (64 tokens) control size and overlap.
The smaller of the configured size and verified embedding context limits the chunk.
The worker counts provider tokens separately from embedding tokens.
For a long document, it summarizes bounded groups and reduces their summaries.

Each reduction carries evidence IDs.
Summary requests have a MODEL_TIMEOUT (600 s) deadline and reserve SUMMARY_OUTPUT_TOKENS (512 tokens) for output.
Validation checks evidence IDs against the input version and rejects detectable unsupported claims.
Uncertainties remain visible. QAS-006 measures factual support on a sample.

### 7.3 Retrieval

```mermaid
sequenceDiagram
    participant A as Agent
    participant G as MCP gateway
    participant R as RAG service
    participant D as PostgreSQL
    A->>G: Submit query and bearer token
    G->>R: Send trusted principal and bounded query
    R->>D: Resolve authorized active partitions
    R->>R: Embed query with active profile
    R->>D: Retrieve lexical and vector candidates
    R->>R: Combine ranks and attach locators
    R-->>A: Return authorized excerpts, citations, mode, and freshness through gateway
```

PostgreSQL uses its `simple` text-search configuration for mixed Polish and English text.
The service uses multilingual embeddings and exact vector search inside authorized partitions.
It combines up to CANDIDATE_LIMIT (100 candidates/channel) using reciprocal rank fusion with RRF_K (60).
It searches extracted evidence and summaries separately. Source evidence takes precedence in citations.
A synthetic excerpt carries an explicit label.

Unavailable embeddings produce lexical results with `retrieval_mode=lexical_degraded`.
The service never compares vectors from different embedding profiles.
Stable IDs break ties. Signed cursors bind the principal, filters, and index generation.
A changed generation invalidates the cursor.

### 7.4 Reindex and removal

The publisher builds a new processing or embedding profile beside the active profile.
It checks corpus coverage and quality before it switches profiles in a transaction.
It retains the prior profile through OBSOLETE_RETENTION (7 days).
A deletion or permission change supersedes older work through the source generation check.
The publisher removes visible chunks immediately.

Retention and backup pins govern deletion of unreferenced artifacts. Archives retain historical content until their retention expires.

## 8. Data model

### 8.1 Relational state

The database keeps native source identifiers as text.
Source and account IDs determine permission boundaries independently of document content.
All SQL uses parameters and explicit transactions.

| Entity | Key and significant fields | Invariant |
| --- | --- | --- |
| `accounts` | Account UUID, connector, subject, status, last access check | Configured identity matches the OAuth subject. |
| `sources` | Source UUID, account UUID, root or query, cursor JSON, scan epoch, status | The cursor belongs to one source configuration revision. |
| `documents` | Document UUID, source UUID, native ID, locator, generation, active version, tombstone | Each source and native ID pair is unique. |
| `versions` | Version UUID, document UUID, source revision, content hash, profile, manifest, state | Each document revision and processing profile pair is unique. |
| `chunks` | Version UUID, ordinal, text, evidence locator, token count, lexical vector | Each version and ordinal pair is unique. |
| `embeddings` | Chunk key, embedding profile UUID, vector | The finite vector matches the profile dimension. |
| `jobs` | Job UUID, event key, stage, attempt, lease owner, expiry, fence, error code | Each version and profile has one logical job per stage. |
| `events` | Source UUID, event key, revision, action, cursor epoch | A repeated source event has the same effect. |
| `principals` | Principal UUID, token digest, expiry, enabled flag | The table stores no bearer token. |
| `grants` | Principal UUID, account or source selector, permissions | Access requires an explicit grant. |
| `profiles` | Profile UUID, model digest, dimensions, prompt hash, extractor version, active flag | Configuration fingerprints are immutable. |
| `backups` | Snapshot UUID, time, archive ID, manifest hash, state, pin expiry | A successful archive has a verified complete manifest. |
| `audit` | Time, correlation ID, principal or job ID, action, status | Retain redacted records for AUDIT_RETENTION (30 days). Exclude content and secret values. |

### 8.2 Artifacts and identity

An immutable artifact has a SHA-256 digest and a path below DATA_ROOT (`/data`).
The repository writes a temporary file, flushes it, renames it atomically, then commits the reference.
A failed transaction leaves an unreferenced blob for garbage collection.
Deduplication preserves separate document identities, permissions, and original references.

Captures include original audio, downloaded photos, sanitized mail snapshots, and raw Docs API snapshots.
Mail snapshots omit unrelated authentication headers and external resources.
Original captures remain available after source deletion, subject to access and retention rules.
A recording's root ID and normalized relative path identify it.
A move within the root can retain identity only with a unique, verified content match.
Ambiguous moves produce a removal and an addition.

### 8.3 Message schemas

JSON schemas require the listed fields and reject unknown properties.

| Message | Required fields |
| --- | --- |
| `SourceEvent` | source_id, event_key, native_id, action, revision, observed_at, source_generation |
| `DocumentManifest` | document_id, version_id, account_id, source_id, kind, original_reference, artifact_hashes, processing_profile |
| `EvidenceChunk` | chunk_id, version_id, ordinal, text, locator, extraction_kind, warnings |
| `Summary` | text, language, evidence_chunk_ids, uncertainties, model_profile, prompt_hash |
| `SearchResult` | document_id, version_id, chunk_id, excerpt, score, original_reference, locator, warnings |
| `OriginalReference` | kind, account_id, native_id, display_name, uri_or_path, availability |
| `TranscriptTurn` | speaker_label, start_seconds, end_seconds, text, part_id, speaker_alignment_status |
| `PhotoDescription` | observed_objects, visible_text, description, uncertain_inferences, model_profile |

The locator type identifies the source.
Audio locators contain time ranges and recording-scoped labels.
Docs locators contain tab IDs, structural indices, and heading paths.
Mail locators contain body part IDs and normalized character ranges.
Photo locators identify an image and optionally a verified region.
Character offsets refer to one immutable extracted version.

### 8.4 Configuration and secrets

The application reads the read-only JSON configuration at `/run/config/config.json`.
Private deployment configuration belongs in the project's ignored `.local_assets/deployment/` directory.
The non-secret example describes endpoints, account templates, model labels, paths, tables, and secret references.
It includes dummy deployment inputs. Public Google APIs use their published endpoints.
The validator rejects unknown fields, duplicate identities, unsafe paths, and example-only configuration before it reads secrets.

Enabled dependencies need explicit source IDs, account IDs, provider selections, and resolved values.
Unused optional dependencies can retain dummy fields.

A capability record contains the endpoint, dependency version, model, context limit, expiry, capabilities, and configuration fingerprint.
Readiness checks cover DNS, certificates, disk identity, access rights, schema, and vector dimensions.
A missing capability blocks only the affected source or route and appears in local status.
Missing TLS or authentication prevents the MCP listener from starting.

The configuration uses VAULT (empty text) and a logical name map in `credentials.secrets`.
Each mapping has `entry`, `key`, and `env`. These select the vault entry, field, and environment variable.
Each entry field has its own logical name. Source and model configuration refer to those names.
The configuration holds no secret values.

| Consumer | Secret references |
| --- | --- |
| Application database | Role password selected by `database.password_secret` |
| Backup database | Role password selected by `database.backup_password_secret` |
| Database administration | Administrative password selected by logical name |
| MCP | TLS key selected by `mcp.tls_private_key_secret` and a supplied token for each principal registration |
| RAG | Cursor signing key selected by `rag.cursor_key_secret` |
| Nextcloud | Read-only account name and app password |
| Google account | OAuth client ID, client secret, and supplied refresh token |
| Broker and direct OpenCode | Separate account name and password for each enabled route |
| Local models and audio | Model API key and optional embedding and audio API keys |
| Borg | Passphrase selected by `backup.passphrase_secret` |

The secrets proxy exposes `Secrets.get_secret(name)`. An unavailable secret raises a redacted `SecretError`.
The provider selection follows the [SRS default](SRS.md#default-values).
With a configured vault, the provider uses `credstore.get_credential`.
The unchanged dependency lookup uses `dependencies.txt` to locate the vault and vault tool by name.
The tool needs cryptography, keyring, and controlled write access to its access log.

Runtime processes never enroll a clone or change administrative keys.

With VAULT (empty text), the environment provider reads the configured variable or its corresponding `_FILE` path.
A file can carry a multiline value. The provider removes both variables after reading.
The application reads only its database, TLS, cursor, and enabled dependency secrets.
The backup role reads only its database password and Borg passphrase.
Each other process reads only the inputs for its operation at startup.

The operator supplies all credentials outside the worker, including refresh tokens, bearer tokens, and database role passwords.
A token uses URL-safe text from at least MCP_TOKEN_MIN_BYTES (32 bytes) of random data.
Each token has its own logical name.
The operator restarts the affected containers after a secret changes.

### 8.5 Model request state

The model router owns the SQLite quota database on the primary disk.
Each record stores the request count for one cloud route and UTC date.
A transaction reserves a request before the router calls the provider.

The broker model adapter owns session and result records on the primary disk.
Their shared key hashes the broker endpoint, workspace, client, model, instruction, and evidence.
A session record contains the broker endpoint, session ID, and command ID.
A result record contains the validated summary for that request.
A lock for each key protects both records.

## 9. Deployment

- **Deployment and configuration:** —

### 9.1 Target environment and images

The deployment requires Ubuntu Server and Docker Compose.
**MISSING:** The target hardware, including CPU, memory, and disk capacities. [#1](https://github.com/npstash/gustaw_rag_worker/issues/1)
Compose builds the common application image from a Git context at an immutable project commit.
Git contexts supply build inputs without maintaining a clone on the target host.
BuildKit secrets or SSH forwarding provide private repository access.
Build arguments, repository URLs, image layers, Compose interpolation, and command arguments carry no secrets.

Compose pulls the PostgreSQL image with pgvector. External source and model services remain separate.
The application, backup, maintenance, and recovery roles use the same application image.
The maintenance role runs once and has no published port.

| Dependency | Container | Use |
| --- | --- | --- |
| Python, Pydantic | Application roles | Typed runtime, configuration, and message validation |
| FastAPI, Uvicorn | Application | Internal HTTP and TLS service |
| Official MCP Python SDK | Application | Protocol negotiation, tool schemas, Streamable HTTP |
| SQLAlchemy, asyncpg, Alembic | Application and maintenance | Persistence, PostgreSQL access, migrations |
| HTTPX, google-auth | Application | HTTP calls subject to HTTP_TIMEOUT (60 s) and access-token refresh |
| Python email parser, lxml | Application | MIME and safe HTML text extraction |
| Pillow, pillow-heif | Application | Photo decode, orientation correction, normalization |
| FFmpeg | Application | Audio normalization and bounded parts |
| PostgreSQL client, Borg | Backup and recovery | Consistent dump, encrypted archive, verification, restore |

The release lock records source and dependency commits, image digests, and package versions.
It records SDK compatibility, Borg release series, and PostgreSQL client and server compatibility.
The image includes application code and its dependency map at `/app`.
It contains no part of the vault tool or its repository.
A vault deployment mounts the vault read-write and the external tool read-only through a Compose override.
The dependency map locates both under the project layout.

Without a vault, each role receives a separate private environment file with mode 600.

The operator supplies the database bootstrap password through a file on the target host's tmpfs.
The operator creates database roles DB_APP_USER (`rag_app`) and DB_BACKUP_USER (`rag_backup`) and their passwords.
The initialized database starts without the bootstrap mount. Database connections never use trust authentication.
Application roles cannot create extensions, manage roles, or bypass maintenance coordination.
A separate local administrator performs migrations.

The TLS private key stays in process memory or private runtime tmpfs.
Public certificates and trust anchors use read-only configuration.
Borg receives its passphrase through a protected file descriptor. Borg arguments and environment contain no passphrase.

### 9.2 Storage and network

PRIMARY_ROOT (`/srv/rag-data`) and BACKUP_ROOT (`/srv/rag-backup`) use separate physical disks with filesystem UUIDs.
Linux filesystems provide permissions and atomic rename.
The application runs as APPLICATION_UID (10001 UID/GID). The application, database, and backup directories have separate owners. RECORDINGS_ROOT (`/srv/phone-recordings`) mounts read-only.
The primary disk stores the database, artifacts, backup staging, and request counters.
A measured capacity shortfall permits relocation of database storage with a fresh backup and restore check.

The backup role can read artifacts and write its staging directory and Borg repository.
The application has no backup repository mount.

Systemd orders Compose startup after both required mounts with `RequiresMountsFor`.
A preflight verifies mount identity before PostgreSQL starts.
Long bind mounts disable automatic directory creation.
The application and backup roles verify configured marker contents, device identity, and free space before writes.
A missing or incorrect primary disk stops writes and prevents readiness or inferred removals.
Below MIN_FREE_BYTES (10737418240 bytes) of free space, new fetches stop and durable work remains available.

Loss of the backup disk during operation marks recovery stale and prevents pruning. Imports continue.

Only the application publishes MCP_PORT (8443 TCP) on LAN_BIND_IP (192.0.2.15).
Inside the container, the listener at MCP_CONTAINER_HOST (0.0.0.0) terminates TLS.
The firewall and Docker forwarding rules restrict IPv4 and IPv6 clients to the permitted LAN, configured by LAN_ALLOWED_CIDR (192.0.2.0/24).
The internal RAG listener uses RAG_BIND (`127.0.0.1:8081`).
Only the private Docker network exposes DB_HOST (Compose service `db`) at DB_PORT (5432 TCP).
The backup service has only the private database network and no listener.

Health checks and metrics have no LAN port. Each Compose health check uses HEALTH_TIMEOUT (5 s).

| Health check | Interval | Consecutive failures before the container becomes unhealthy |
| --- | --- | --- |
| Application | APP_HEALTH_INTERVAL (30 s) | APP_HEALTH_RETRIES (3 attempts) |
| Database | DB_HEALTH_INTERVAL (10 s) | DB_HEALTH_RETRIES (6 attempts) |

The application has outbound access to Google and permitted model services.
Containers require no host network, privileged mode, or Docker socket.

A container cannot use its own loopback or a host gateway to reach a host-loopback-only audio service.
The default bridge URLs map the container gateway alias to the target host.
A containerized dependency can join a private network.
A native dependency can use a dedicated bridge address restricted to the application subnet.
The application does not reconfigure existing listeners.
The deployment permits HTTP model traffic only on a trusted isolated network.

An untrusted LAN segment requires a verified TLS frontend or encrypted tunnel.
Google, broker, and Nextcloud connections verify certificates with the configured trust anchors.

### 9.3 Backup and restore

The backup role owns the encrypted BORG_REPOSITORY (`/backup/borg/gustaw_rag_worker`) on the backup disk.
The repository uses BORG_ENCRYPTION (`repokey-blake2`) with a pinned stable Borg release.
It shares neither the Nextcloud backup repository nor its key.
The backup contains imported captures, derived evidence, relational state, queues, profiles, and redacted audit records within AUDIT_RETENTION (30 days).
It includes CONFIG_SCHEMA (version 1), role definitions without passwords, certificates, non-secret configuration, the release lock, and manifests.
Source servers retain responsibility for their other content.
Temporary files, incomplete downloads, model binaries, and build caches are outside the archive.

A maintenance lock coordinates writers that change visible state or credential metadata.
The coordinator drains active publications. It copies artifacts referenced by the repeatable-read snapshot in blocks of BACKUP_COPY_BLOCK (1048576 bytes).
Garbage collection cannot delete pinned artifacts.
The matching PostgreSQL dump client uses the exported snapshot while the exporting transaction remains open.
The coordinator records the durable dump, artifact pins, manifest, and hashes before releasing publication coordination.
It never copies live database files as ordinary files.

The backup takes an online SQLite snapshot of quota counters.
It copies broker session and result records under their command locks outside the database maintenance lock.
Recovery does not depend on a live broker session.

Borg archives the staged data and pinned artifacts.
Each backup command has a BACKUP_COMMAND_TIMEOUT (3600 s) deadline and a BACKUP_OUTPUT_MAX (1048576 bytes) output limit.
The coordinator verifies the archive, records the completion time, then releases the pins.
A failed archive retains its pins and the last verified archive.
Cleanup of expired pins requires a verified orphan check.
The operator can inspect staging and pins after a coordinator failure.

BACKUP_INTERVAL (86400 s) controls the schedule, with catch-up after a missed interval.
Retention applies only to ARCHIVE_PREFIX (`gustaw_rag_worker-`).
KEEP_DAILY (7 archives), KEEP_WEEKLY (4 archives), and KEEP_MONTHLY (6 archives) select retention buckets.
Borg prunes only after archive verification. Compaction follows a successful prune.

BACKUP_CHECK_INTERVAL (7 days) controls integrity checks. RESTORE_DRILL_INTERVAL (30 days) controls isolated restores.
Two local drives cover primary disk failure. They do not cover loss of the target host.

The operator recovers credentials separately from the vault or an independently protected secret store.
The backup role has no application plaintext secrets.
Encrypted vault data, administrative recovery access, the Borg recovery key, and passphrase require independent recovery coverage.
Recovery material stays outside the primary disk and ordinary application access.
The recovery manifest identifies covered credential revisions without values.
A changed revision makes coverage stale until the operator updates the recovery set.
Recovery readiness requires both a verified data archive and current credential recovery coverage.

The recovery role needs only a verified surviving archive, independent credentials, an empty target, and a compatible isolated database.
It uses a private recovery network, separate configuration, and a dedicated administrative database identity.
The runtime roles do not own restored objects.
Integrity checks cover the archive, extracted file hashes, and active database references.
Restore invalidates outstanding leases, resets unfinished jobs, revokes restored principals, and leaves imports paused.

Source reconciliation precedes restored access. An expired Gmail marker requires full inventory.
A changed embedding profile requires a rebuild before vector retrieval.
Unreachable sources stay hidden except during an explicitly isolated archival review.
The operator supplies new tokens and reconciles permissions before activating production paths.

A migration requires a verified backup and a compatibility check on an isolated restored copy.
Migrations use transactions where supported.
An incompatible migration requires the previous image and a compatible snapshot for rollback.
The system does not downgrade schemas or PostgreSQL major versions automatically.
Changed extractors, prompts, or models change the processing-profile hash.

### 9.4 Verification environment

Static, unit, functional, and quality checks use `tests/static/`, `tests/unit/`, `tests/functional/`, and `tests/qas/`, respectively.
Each phase runs even if a previous phase fails. Test output belongs in the project's `.local_assets/` directory.
The [STP](STP.md) defines manual procedures.

## 10. Architecture decisions

[Architecture decision log](ADL.md)

## 11. Open issues

- **MISSING:** Installed hardware, memory, CPU allocation, disk sizes, and storage throughput on the target host. [#1](https://github.com/npstash/gustaw_rag_worker/issues/1)
- **MISSING:** Source roots, account list, photo folders, Google project identifiers, and consent configuration. [#2](https://github.com/npstash/gustaw_rag_worker/issues/2)
- **MISSING:** A verified diarization backend and its long-recording capabilities. [#3](https://github.com/npstash/gustaw_rag_worker/issues/3)
- **MISSING:** Model IDs, digests, context limits, embedding dimensions, and verified vision capabilities. [#4](https://github.com/npstash/gustaw_rag_worker/issues/4)
- **MISSING:** Deployed broker and OpenCode API versions and verified session tool isolation. [#5](https://github.com/npstash/gustaw_rag_worker/issues/5)
- **MISSING:** Dedicated broker authorization or an accepted operational trust boundary. [#6](https://github.com/npstash/gustaw_rag_worker/issues/6)
- **MISSING:** Build repository, immutable commits, image digests, and certificate identity. [#7](https://github.com/npstash/gustaw_rag_worker/issues/7)
- **MISSING:** Credential mappings, disk UUIDs, and independent recovery material. [#8](https://github.com/npstash/gustaw_rag_worker/issues/8)
- **MISSING:** Container layout for the provisioning user, a tmpfs home, and XDG mounts at matching paths. [#9](https://github.com/npstash/gustaw_rag_worker/issues/9)
- **MISSING:** Role-specific file mounts for secrets supplied by file, including the TLS key. [#10](https://github.com/npstash/gustaw_rag_worker/issues/10)

## 12. Default values

The [SRS](SRS.md#default-values) defines the vault selection default.
The [QAS](QAS.md#default-values) defines evaluation values, the configured backup interval, and container memory limits.
The endpoint rows below describe the address roles without deployment host names.

| Name | Default | Unit | Configuration key | Meaning |
| --- | --- | --- | --- | --- |
| CONFIG_SCHEMA | 1 | version | schema_version | Initial configuration contract |
| SYSTEM_NAME | gustaw_rag_worker | name | system_name | Project identity |
| LAN_BIND_IP | 192.0.2.15 | IPv4 address | deployment.lan_ip | Documentation-only host address |
| LAN_ALLOWED_CIDR | 192.0.2.0/24 | CIDR | deployment.lan_cidr | Documentation-only client network |
| MCP_PORT | 8443 | TCP port | mcp.port | Sole published application port |
| MCP_PROTOCOL | 2025-11-25 | protocol version | mcp.protocol | Deliberate compatibility baseline |
| MCP_CONTAINER_HOST | 0.0.0.0 | address | mcp.listen_host | Container listener, constrained by host publish address |
| MCP_PATH | /mcp | path | mcp.path | MCP transport endpoint |
| MCP_PUBLIC_URL | HTTPS on the target host, port 8443, path /mcp | URL | mcp.public_url | Public MCP endpoint in the example |
| RAG_BIND | 127.0.0.1:8081 | socket | rag.internal_bind | Container-only RAG listener |
| PRIMARY_ROOT | /srv/rag-data | host path | storage.host_primary_root | Primary mounted filesystem |
| RECORDINGS_ROOT | /srv/phone-recordings | host path | storage.host_recordings_root | Read-only source mount |
| BACKUP_ROOT | /srv/rag-backup | host path | storage.host_backup_root | Separate mounted backup filesystem |
| DATA_ROOT | /data | container path | storage.data_root | Persistent artifacts |
| MIN_FREE_BYTES | 10737418240 | bytes | storage.minimum_free_bytes | Stop new fetches below this reserve |
| DB_HOST | Compose service `db` | Docker DNS name | database.host | Private database endpoint |
| DB_PORT | 5432 | TCP port | database.port | Private database socket |
| DB_NAME | gustaw_rag_worker | identifier | database.name | Database |
| DB_SCHEMA | rag | identifier | database.schema | Application schema |
| DB_APP_USER | rag_app | identifier | database.app_user | Restricted application role |
| DB_BACKUP_USER | rag_backup | identifier | database.backup_user | Snapshot and coordination role |
| MCP_TOKEN_MIN_BYTES | 32 | bytes | — | Minimum random input for an operator-supplied token |
| MCP_TOKEN_MIN_CHARACTERS | 43 | characters | — | Minimum length of a given MCP bearer token |
| TOKEN_TTL | 90 | days | mcp.token_ttl_days | Maximum baseline token lifetime |
| MCP_REQUEST_BYTES | 1048576 | bytes | mcp.request_bytes | Maximum request size |
| MCP_REQUEST_TIMEOUT | 60 | s | mcp.request_timeout_seconds | Authenticated request deadline |
| MCP_CONCURRENT_REQUESTS | 2 | requests | mcp.concurrent_requests_per_principal | Concurrent requests per principal |
| BACKUP_COMMAND_TIMEOUT | 3600 | s | — | Backup subprocess deadline |
| BACKUP_OUTPUT_MAX | 1048576 | bytes | — | Backup command output limit |
| BACKUP_COPY_BLOCK | 1048576 | bytes | — | Artifact copy block |
| MCP_REQUEST_RATE | 60 | requests/minute/principal | mcp.requests_per_minute_per_principal | Rate ceiling |
| READ_MAX_CHARS | 16000 | characters | mcp.read_max_characters | Bounded document read |
| CHUNK_TOKENS | 512 | tokens | rag.chunk_tokens | Target chunk size |
| CHUNK_OVERLAP | 64 | tokens | rag.chunk_overlap | Adjacent chunk overlap |
| SEARCH_LIMIT | 10 | results | rag.search_default_limit | Default page size |
| SEARCH_MAX_LIMIT | 50 | results | rag.search_max_limit | Maximum page size |
| CANDIDATE_LIMIT | 100 | candidates/channel | rag.candidate_limit | Fusion input bound |
| RRF_K | 60 | rank constant | rag.rrf_k | Reciprocal rank fusion offset |
| POLL_INTERVAL | 300 | s | worker.poll_seconds | Source poll interval |
| RECONCILE_INTERVAL | 86400 | s | worker.reconcile_seconds | Complete inventory interval |
| FILE_STABLE_WINDOW | 60 | s | worker.file_stable_seconds | Recording stability window |
| MISSING_SCANS | 2 | scans | worker.missing_complete_scans | Complete absent scans before inferred removal |
| SOURCE_ACCESS_TTL | 86400 | s | worker.source_access_ttl_seconds | Maximum unverified collection access age |
| WORKER_CONCURRENCY | 2 | jobs | worker.concurrency | Global extraction workers |
| MODEL_CONCURRENCY | 1 | requests | worker.model_concurrency | Shared model work ceiling |
| JOB_ATTEMPTS | 6 | attempts | worker.attempts | Includes first attempt |
| BACKOFF_INITIAL | 5 | s | worker.backoff_initial_seconds | Retry delay base |
| BACKOFF_MAX | 900 | s | worker.backoff_max_seconds | Local retry delay ceiling |
| JOB_LEASE | 120 | s | worker.lease_seconds | Claim lifetime without renewal |
| LEASE_RENEW | 30 | s | worker.lease_renew_seconds | Claim renewal interval |
| HTTP_TIMEOUT | 60 | s | worker.http_timeout_seconds | Ordinary dependency request timeout |
| MODEL_TIMEOUT | 600 | s | worker.model_timeout_seconds | Generation deadline |
| AUDIO_TIMEOUT | 14400 | s | worker.audio_timeout_seconds | Long recording request deadline |
| QUEUE_HIGH_WATER | 10000 | jobs | worker.queue_high_water | Discovery backpressure threshold |
| SOURCE_MAX_BYTES | 33554432 | bytes | worker.source_max_bytes | Maximum source object |
| SOURCE_MEMORY_CEILING | 67108864 | bytes | — | Maximum buffered source size |
| IMAGE_MAX_PIXELS | 40000000 | pixels | worker.image_max_pixels | Decoder memory defense |
| AUDIT_RETENTION | 30 | days | worker.audit_retention_days | Redacted audit lifetime |
| OBSOLETE_RETENTION | 7 | days | worker.obsolete_version_retention_days | Old version rollback and garbage-collection delay |
| MODEL_CLOUD_ALLOWED | false | boolean | models.cloud_allowed | No cloud model disclosure by default |
| SUMMARY_OUTPUT_TOKENS | 512 | tokens | models.summary_output_tokens | Summary output bound |
| BROKER_URL | HTTPS through the Docker host gateway, port 38443 | URL | models.broker.base_url | Local broker through the host bridge |
| BROKER_AGENT | rag-local-example | name | models.broker.agent | Dedicated tool-disabled profile |
| OPENCODE_URL | HTTP through the Docker host gateway, port 4096 | URL | models.opencode.base_url | Optional direct adapter |
| LM_STUDIO_URL | http://192.0.2.18:1234/v1 | URL | models.lm_studio.base_url | Dummy local-network model server |
| OLLAMA_URL | HTTP through the Docker host gateway, port 11434 | URL | models.ollama.base_url | Local embeddings and optional text model |
| EMBEDDING_MODEL | embeddinggemma | model ID | models.ollama.embedding_model | Candidate; validate availability and quality |
| EMBEDDING_DIMENSIONS | 768 | dimensions | models.ollama.embedding_dimensions | Candidate profile; reject runtime mismatch |
| AUDIO_URL | HTTP through the Docker host gateway, port 38445 | URL | audio.base_url | Local transcription endpoint |
| AUDIO_PART_BYTES | 24000000 | bytes | audio.part_max_bytes | Conservative encoded upload bound |
| AUDIO_OVERLAP | 2 | s | audio.overlap_seconds | Cross-part timestamp overlap |
| ALLOW_INCOMPLETE_DIARIZATION | false | boolean | audio.allow_incomplete_diarization | Keep complete-audio requirement strict |
| NEXTCLOUD_URL | HTTPS URL of the AIO frontend | URL | sources.nextcloud.base_url | Example AIO frontend |
| BORG_REPOSITORY | /backup/borg/gustaw_rag_worker | path | backup.repository | Dedicated archive repository |
| BORG_ENCRYPTION | repokey-blake2 | Borg mode | backup.encryption | Borg stable-series encrypted repository |
| KEEP_DAILY | 7 | archives | backup.keep_daily | Daily retention buckets |
| KEEP_WEEKLY | 4 | archives | backup.keep_weekly | Weekly retention buckets |
| KEEP_MONTHLY | 6 | archives | backup.keep_monthly | Monthly retention buckets |
| BACKUP_CHECK_INTERVAL | 7 | days | backup.check_interval_days | Archive and repository check interval |
| RESTORE_DRILL_INTERVAL | 30 | days | backup.restore_drill_days | Isolated restore drill interval |
| ARCHIVE_PREFIX | gustaw_rag_worker- | prefix | backup.archive_prefix | Dedicated retention selection |
| APPLICATION_UID | 10001 | UID/GID | compose.services.app.user | Non-root application identity |
| APP_HEALTH_INTERVAL | 30 | s | compose.services.app.healthcheck.interval | Application health interval |
| HEALTH_TIMEOUT | 5 | s | compose.services.*.healthcheck.timeout | Health command timeout |
| APP_HEALTH_RETRIES | 3 | attempts | compose.services.app.healthcheck.retries | Application health failure threshold |
| DB_HEALTH_INTERVAL | 10 | s | compose.services.db.healthcheck.interval | Database health interval |
| DB_HEALTH_RETRIES | 6 | attempts | compose.services.db.healthcheck.retries | Database health failure threshold |
| CLOUD_REQUEST_CAP | 0 | requests/day | models.cloudflare.daily_request_cap | Cloud route disabled until configured |
