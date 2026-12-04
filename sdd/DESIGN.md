# Design — gustaw_rag_worker

The implementation status and verification results appear in [IMPLEMENTATION.md](IMPLEMENTATION.md).
Runtime defaults are defined in [CONFIGURATION.md](CONFIGURATION.md).
External facts and integration evidence are linked in [SOURCES.md](SOURCES.md).

## 1. Overview

The worker imports personal evidence and feeds an embedded local RAG service.
Authenticated agents retrieve evidence through MCP, with references to the original resources.

The baseline includes the RAG backend because no existing RAG product or API was specified.
A replaceable RAG interface permits a later external backend without changing source connectors.

## 2. Architectural drivers

- Functional behavior: [SRS.md](SRS.md).
- Quality targets: [QAS.md](QAS.md).
- Ubuntu Server on the target host; shared compute with existing audio and model services.
- Configurable primary USB storage and a separate backup USB disk.
- One application image; dependency images may run separately.
- MCP is the only LAN listener owned by this project.
- Cloud model processing is opt-in. Direct Google source access remains allowed.
- Source data can contain malicious instructions and sensitive personal information.

## 3. System context — C4 level 1

```mermaid
flowchart LR
    O[Operator] -->|local CLI through Docker| R[gustaw_rag_worker]
    A[LAN agents] -->|authenticated MCP over HTTPS| R
    R -->|read files| F[Phone recording storage]
    R -->|read photos over WebDAV HTTPS| N[Nextcloud AIO]
    R -->|OAuth and read-only HTTPS APIs| G[Gmail and Google Docs]
    R -->|audio multipart HTTP| T[Local audio service]
    R -->|HTTPS commands and SSE| B[Agent Broker]
    B -->|provider API| C[OpenCode or Claude SDK]
    C -->|model API| M[LM Studio, Ollama, or allowed cloud]
    R -->|vision and embeddings HTTP API| L[Local model services]
    R -->|encrypted archives on mounted filesystem| U[Backup USB disk]
```

Existing services are dependencies, not components administered by gustaw_rag_worker.
The worker does not start, stop, or reconfigure Agent Broker, OpenCode, or Nextcloud.
Original resource links do not grant access to the corresponding source system.

## 4. Containers — C4 level 2

```mermaid
flowchart TB
    A[LAN agent] -->|HTTPS MCP| API
    subgraph APP[Application container: common Python image]
        API[MCP gateway process] -->|HTTP on container loopback| RAG[RAG service process]
        W[Worker process] -->|HTTP on container loopback| RAG
        W -->|atomic file writes| S[(Immutable artifact store)]
    end
    RAG -->|SQL on private Docker network| DB[(PostgreSQL with pgvector)]
    W -->|SQL queue and source state| DB
    subgraph BK[Backup container: same application image]
        B[Backup scheduler and Borg] -->|read pinned artifacts| S
    end
    B -->|SQL snapshot and maintenance coordination| DB
    B -->|encrypted filesystem archive| USB[(Separate backup USB disk)]
    W -->|outbound requests| E[Source and model dependencies]
    RAG -->|query embeddings| E
```

The application uses typed Python, FastAPI, Uvicorn, and the official MCP Python SDK.
The image contains the matching PostgreSQL client, Borg, and media normalization tools.
A small process supervisor terminates the container when a required process exits unexpectedly.
Docker restart policy recovers the container; database leases recover unfinished work.

PostgreSQL owns durable source state, jobs, authorization metadata, and the retrieval index.
pgvector provides vectors; PostgreSQL text search provides lexical retrieval.
This removes a separate message broker and a separate vector database.

The backup role has no listener and no model credentials.
It can read application artifacts and write its staging folder and backup repository.
The application role cannot mount or delete the backup repository.

## 5. Components — C4 level 3

### 5.1 Application

```mermaid
flowchart LR
    S[Scheduler] --> C[Source connectors]
    C --> J[Durable event and job repository]
    J --> P[Stage executor]
    P --> X[Extraction adapters]
    P --> M[Policy-aware model router]
    P --> A[Artifact repository]
    P --> R[RAG publisher]
    G[MCP gateway] --> Z[Principal authorization]
    Z --> Q[Retrieval engine]
    Q --> E[Embedding adapter]
    Q --> D[Database repository]
    K[Secrets proxy] --> C
    K --> M
    K --> E
    K --> G
```

| Component | Responsibility |
| --- | --- |
| Scheduler | Poll sources fairly, reconcile inventories, renew leases, and schedule repairs |
| Connectors | Return normalized source events and explicit cursor proposals |
| Stage executor | Run bounded stages and save immutable outputs before stage completion |
| Extraction adapters | Normalize mail, Docs, images, and timestamped audio |
| Model router | Enforce local/cloud policy and validate model capabilities |
| RAG publisher | Prepare chunks and embeddings; publish a coherent version |
| Retrieval engine | Enforce ACLs, combine lexical and vector results, and construct citations |
| Secrets proxy | Give each secret by its logical name, from the vault or from the environment; see section 6.6 |
| Artifact repository | Store content-addressed blobs and manifests with atomic writes |
| Local CLI | Manage jobs and maintenance without an administration HTTP listener |

### 5.2 Backup

The backup coordinator creates a database dump and an immutable artifact manifest.
It pins referenced artifacts against garbage collection until the archive completes.
The Borg adapter manages encryption, integrity checks, retention, and archive status.

## 6. Interfaces

### 6.1 MCP endpoint

The gateway serves `/mcp` with Streamable HTTP and TLS.
MCP protocol baseline is MCP_PROTOCOL (`2025-11-25`); negotiate compatible versions through the SDK.
POST supports initialization, notifications, `tools/list`, and `tools/call`.
GET returns the transport-permitted method error when no server event stream is offered.
The baseline uses stateless JSON responses and does not treat session identifiers as credentials.
See the [MCP transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).

Each request requires a provisioned opaque bearer token.
The gateway maps its digest to a principal, permissions, expiry, and revocation state.
TLS protects token transport; constant-time comparison protects token verification.
The worker does not make tokens. The operator makes each token and gives it as a secret.
`principal create` reads the token through the secrets proxy and stores only its SHA-256 digest.
It rejects a token shorter than MCP_TOKEN_MIN_CHARACTERS (43 characters); see [CONFIGURATION.md](CONFIGURATION.md).

This is a provisioned-token deployment profile, not a complete MCP OAuth authorization server.
Clients must support a configured Authorization header and the local certificate authority.
OAuth discovery-only clients are outside the initial compatibility target.
A later OAuth profile must implement the [MCP authorization specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization).

Validate Host and Origin against configured allowlists.
A missing Origin is accepted for authenticated non-browser clients.
A supplied unauthorized Origin returns HTTP forbidden.
Reject tokens in URLs. Disable permissive CORS and HTTP redirects.

| Tool | Input | Result |
| --- | --- | --- |
| `search` | Query text, optional source/account/date filters, limit, opaque cursor | Ranked excerpts, citations, next cursor, retrieval mode, freshness |
| `read_document` | Document ID, optional version ID, offset, bounded length | Authorized extracted text, summary, evidence locators, warnings |
| `get_source` | Document ID | Original URI or filename, source account, revision, source availability |
| `source_status` | Optional authorized source IDs | Last successful scan, lag, degraded stages; no secrets or dependency addresses |

No tool can import, delete, execute shell commands, or change configuration.
Input schemas reject unknown properties, oversized strings, malformed dates, and invalid enum values.
Use UTC timestamps with explicit offsets in messages.
Treat user filters as further restrictions on server permissions, never replacements.
A denied document ID returns the same public result as an absent document ID.

Errors use a stable code, a safe message, retryability, and an opaque correlation ID.
Codes include `invalid_argument`, `not_found`, `rate_limited`, `dependency_unavailable`, and `stale_cursor`.
Transport authentication failures use HTTP authentication errors before tool dispatch.

### 6.2 Internal RAG service

The RAG service binds only container loopback at RAG_BIND (`127.0.0.1:8081`).
It has no Docker port mapping.

| Operation | Contract |
| --- | --- |
| `PUT /internal/versions/{version_id}` | Idempotent staging with a document manifest and validated chunk records |
| `POST /internal/versions/{version_id}/publish` | Atomically replace the visible version if its source generation remains current |
| `POST /internal/documents/{document_id}/hide` | Idempotent tombstone with a reason and source generation |
| `POST /internal/search` | Principal context, query, bounded filters, and pagination |
| `GET /internal/documents/{document_id}` | Authorized bounded content read |
| `GET /internal/health` | Local liveness and readiness without content |

Principal context originates only from the gateway or local CLI.
The service rechecks authorization in database queries.
The worker may publish content; it cannot create caller permissions.
An external RAG adapter must preserve publication, authorization, deletion, and citation semantics.
An adapter that cannot enforce them is rejected.

### 6.3 Source connectors

| Source | Interface and behavior |
| --- | --- |
| Local audio | Read-only mounted roots; periodic walk plus optional filesystem events |
| Nextcloud | `PROPFIND` with bounded depth; `GET` with ETag validation through WebDAV |
| Gmail | `users.getProfile`, `messages.list/get`, and `history.list`; read-only OAuth scope |
| Google Docs | Drive `files.list/get`, `changes.getStartPageToken/list`; Docs `documents.get` |

Nextcloud uses a dedicated account with source read permissions and an app password.
Never read the AIO database or its managed data directory directly.
Use `oc:fileid` as identity and ETag as the revision hint.
Store the WebDAV path and the user-facing Nextcloud file link.
Renames change locators without creating a new identity.
A server without stable file IDs must use path identity and explicitly report that limitation.
See [Nextcloud WebDAV](https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/basic.html).

Gmail uses message IDs as identities, scoped by the configured account ID.
Decode MIME bodies; prefer plain text or safely extracted HTML text.
Keep subjects, sender and recipient fields, dates, thread IDs, and RFC Message-ID.
Do not fetch remote images or links. Record attachment metadata without importing attachment content.
Use `https://mail.google.com/mail/u/?authuser=<account>#all/<message-id>` as a best-effort browser locator.
Also return the account, Gmail ID, and RFC Message-ID because browser routing can change.
Trash and spam are excluded by the baseline filter.
History events are filtered locally because history listing does not apply a mail search query.

Google Docs uses Drive file IDs, not titles, as identities.
The baseline includes readable native Google Docs in configured account scopes, excluding trashed files.
Shared drives require explicit drive IDs and the corresponding Drive API parameters.
Traverse every Docs tab with `includeTabsContent=true`, including nested tabs.
Preserve structural positions and tab IDs in evidence locators.
Document embedded images and unresolved content as extraction warnings; do not silently claim complete image extraction.
Use the native Docs URL, with a tab locator when available.
See [Docs tabs](https://developers.google.com/workspace/docs/api/how-tos/tabs).

### 6.4 Audio adapter

Use multipart `POST /v1/audio/transcriptions` with `response_format=verbose_json`.
The Gustaw profile sends `speakers=diarize` and `preferences=background,quality`.
These fields are extensions, not generic OpenAI guarantees.
Read `dialogue`, `speakers_status`, segment timestamps, and warnings.
Anonymous speaker labels are scoped to one recording; they are not personal identities.

Probe upload limits and supported response fields before enabling the profile.
For long files, normalize and split below AUDIO_PART_BYTES (24000000 bytes).
Keep AUDIO_OVERLAP (2 s) between neighboring parts and preserve absolute time offsets.
Without cross-part speaker alignment, prefix speaker labels with the part ID.
Never merge equal labels across independent responses without evidence.
Store original audio unchanged; normalized parts are temporary artifacts.

The optional async Gustaw API can lose jobs on service restart.
Persist the remote job ID, poll its state, and requeue from the original on a confirmed missing job.
A synchronous retry can also repeat upstream computation; publication remains idempotent.

An unavailable diarizer produces `blocked_capability` for the complete version.
The operator may explicitly enable incomplete transcript publication.
Such results expose `diarization_incomplete`; they do not satisfy the full audio release check.

### 6.5 Model adapters

Use Agent Broker for default text summaries with a dedicated local-only OpenCode agent profile.
Create an isolated session through `/agents/{agent}/sessions`.
Connect its event stream before posting `/commands`.
Persist session and command IDs; delete the session after storing a validated final result.
Do not assume unlimited command deduplication: the broker documents only its last command.
After ambiguous delivery, inspect session state and results before a retry.

The broker exposes a privileged shared account in its current design.
It does not provide a per-agent authorization boundary.
Use a dedicated broker instance or gateway policy for production isolation.
Never give this credential to the summarization model.

Direct OpenCode is an optional adapter.
Use the deployed server's OpenAPI contract; do not equate it with OpenAI chat completions.
The local broker design and public OpenCode documentation describe different route families.
Contract verification is required before enabling either route.
See [OpenCode server](https://opencode.ai/docs/server/).

Use direct local OpenAI-compatible vision requests to LM Studio when broker image input is unsupported.
Send normalized image bytes, not a URL that the model service must fetch.
A text-only Qwen model cannot satisfy the vision requirement.
Probe image understanding with a fixture; a successful HTTP response alone is insufficient.

Use Ollama `/api/embed` for the baseline embedding adapter.
Set truncation off; reject unexpected dimensions or non-finite values.
Store model digest, dimensions, tokenizer profile, and normalization policy with every embedding profile.
See [Ollama embeddings](https://docs.ollama.com/api/embed).

Cloudflare GLM and broker Claude routes are optional cloud routes.
Their availability, model identity, quotas, and image support are deployment inputs, not assumed facts.
Cloud routes remain disabled under MODEL_CLOUD_ALLOWED (`false`).
A local failure never implicitly enables cloud processing.
Cloud policy applies to queries, source text, images, summaries, and diagnostic payloads.
All sessions disable tools, shell access, filesystem access, web access, and MCP calls.
If the route cannot enforce this isolation, the worker rejects that route.

### 6.6 Secrets interface

The worker reads each secret through `Secrets.get_secret(name)` of its copy of `secrets_proxy.py`.
`name` is a logical secret name of the configuration section `credentials.secrets`.
A secret that is not available raises `SecretError`. Its message holds no secret value.
`open_secrets` selects the provider one time, at the start of a process:

- `credentials.vault` names a vault: `VaultSecrets` reads each secret with `credstore.get_credential`.
  `dependencies.txt` gives the folders of the vault and of maya-agent-kit.
- `credentials.vault` is empty: `EnvSecrets` reads each variable or its `_FILE`, then removes both variables.

There is no fallback to the other provider.
Each process opens only the secrets of its command; a missing secret stops the process.
The worker never writes, creates, generates, rotates, or stores a secret.
[CONFIGURATION.md](CONFIGURATION.md) defines the secret names, the variables, and the commands that read them.

## 7. Key flows

### 7.1 Discovery and processing

```mermaid
sequenceDiagram
    participant S as Source
    participant W as Worker
    participant D as PostgreSQL
    participant M as Model service
    participant R as Local RAG
    W->>S: Read next inventory or change page
    W->>D: Commit events, jobs, and next cursor together
    W->>D: Claim leased job with fencing token
    W->>S: Fetch stable revision
    W->>M: Extract or summarize under allowed policy
    M-->>W: Structured output
    W->>W: Validate and persist immutable artifacts
    W->>R: Stage version and embeddings
    R->>D: Publish if source generation still matches
    W->>D: Complete job with lease fencing check
```

Event durability and extraction progress are separate.
A source cursor advances after durable event insertion, not after model completion.
A cursor transaction fails if a page cannot be fully represented as jobs or explicit terminal exclusions.
Use a unique event key and upserts to make page replay safe.

For initial Gmail import, capture a history marker before the inventory scan.
After the scan, drain history from that marker to close the concurrent-change window.
An expired marker restarts reconciliation; it does not authorize mass deletion.
Gmail documents full resynchronization after an invalid history ID.
See [Gmail synchronization](https://developers.google.com/workspace/gmail/api/guides/sync).

For Drive, capture a start token before inventory and drain changes after inventory.
Persist each returned continuation token with its events.
Adopt the final start token only after the final page commits.
See [Drive changes](https://developers.google.com/workspace/drive/api/guides/manage-changes).

Local files must pass stable size and modification-time checks across FILE_STABLE_WINDOW (60 s).
Hash during the final read; compare metadata before and after that read.
Reject symlink traversal and files that change during the read.
For Nextcloud, retry a mismatched ETag without publishing mixed content.
For Docs, compare Drive metadata before and after extraction and retry detected changes.
Metadata cannot prove a source snapshot under all races; periodic reconciliation repairs missed concurrent edits.

A failed or incomplete scan cannot mark unseen items deleted.
Deletion needs an explicit source event or absence in completed reconciliation scans.
Local root disappearance or wrong disk identity pauses the source and creates no deletion events.
A confirmed access-denied response hides the affected item immediately.
An account authorization failure hides that account's collection until authorization is restored.
Network errors retain the last authorized snapshot and expose its age.
SOURCE_ACCESS_TTL (86400 s) then hides stale collections until a successful access check.

### 7.2 Stage states and retries

`discovered -> fetched -> extracted -> summarized -> embedded -> published` is the normal stage order.
Each stage has `pending`, `leased`, `retry_wait`, `blocked_capability`, `blocked_auth`, `dead_letter`, or `done` state.

Lease renewal carries a fencing token. Expired holders cannot publish or complete a job.
Long remote calls renew leases independently from response reads.
Retry transient timeouts, quota errors, and server errors with jitter and bounded exponential delays.
Honor `Retry-After`; it can delay beyond the local backoff ceiling.
Permanent schema errors and unsupported types go to a visible terminal state.
Credential failures block the account instead of consuming its retry budget.

The maximum attempts include the initial attempt.
Retry budget exhaustion moves the job to `dead_letter` with an operator retry action.
Separate source queues and a fair scheduler prevent a large mailbox from starving recordings.
Backpressure limits discovery when queued jobs reach QUEUE_HIGH_WATER (10000 jobs).
The repository saves excess events from an accepted page with its continuation cursor.
It admits those events as queue space becomes available.
A recovering source can process jobs while retrieval keeps its evidence hidden.
A complete fresh scan restores visibility in the transaction that commits its changes.

### 7.3 Retrieval

```mermaid
sequenceDiagram
    participant A as Agent
    participant G as MCP gateway
    participant R as RAG
    participant D as PostgreSQL
    A->>G: search with bearer token
    G->>G: Authenticate and derive principal
    G->>R: Query with trusted principal context
    R->>D: Resolve allowed active source/account partitions
    R->>R: Embed query using active profile
    R->>D: Filtered lexical and vector retrieval
    R->>R: Fuse ranks and attach evidence locators
    R-->>A: Excerpts, citations, mode, freshness
```

Use multilingual embeddings and PostgreSQL's `simple` text-search configuration for mixed Polish and English text.
Begin with exact vector search inside authorized partitions.
This gives predictable filtering; approximate indexing is a later performance option.
See [pgvector](https://github.com/pgvector/pgvector).

Combine vector and lexical rankings with reciprocal rank fusion and RRF_K (60).
Search extracted evidence and summaries separately; prefer source evidence for returned citations.
An inferred summary must never replace an original excerpt without an explicit synthetic-evidence label.
When embeddings are unavailable, return lexical results with `retrieval_mode=lexical_degraded`.
Never compare vectors from different embedding profiles.
Use deterministic ID tie-breaking and signed cursors bound to the principal, filters, and index generation.
A changed generation invalidates the cursor; it does not silently skip results.

### 7.4 Reindex and removal

Build new processing or embedding profiles beside the active profile.
Verify corpus coverage and quality before switching the active profile in a transaction.
Keep the previous profile until the rollback window ends.
A deletion or ACL change wins over an older processing job through the source generation check.
Remove visible chunks immediately; garbage-collect unreferenced artifacts after retention and backup pins allow it.
Backups retain historical content until their retention periods expire.

## 8. Data model

### 8.1 Relational state

Schema and table names are defined in CONFIGURATION.
All identifiers below are logical names; identifiers from sources are stored as text without numeric conversion.

| Entity | Key and significant fields | Invariants |
| --- | --- | --- |
| `accounts` | Account UUID, connector, subject, status, last access check | Configured account identity must match OAuth subject |
| `sources` | Source UUID, account UUID, root or query, cursor JSON, scan epoch, status | Cursor belongs to one source configuration revision |
| `documents` | UUID, source UUID, native ID, locator JSON, source generation, active version, tombstone | Unique source UUID and native ID |
| `versions` | UUID, document UUID, source revision, content hash, processing profile, artifact manifest, state | Unique document revision and processing profile |
| `chunks` | Version UUID, ordinal, text, evidence locator, token count, lexical vector | Unique version and ordinal |
| `embeddings` | Chunk key, embedding profile UUID, vector | One finite vector with the profile's declared dimension |
| `jobs` | UUID, event key, stage, attempt, lease owner, expiry, fencing token, error code | One logical stage job per version and profile |
| `events` | Source UUID, event key, revision, action, cursor epoch | Durable deduplication of source events |
| `principals` | UUID, token digest, expiry, enabled flag | No plaintext bearer tokens |
| `grants` | Principal UUID, account/source selector, permissions | Default deny; no global implicit grant |
| `profiles` | UUID, model digest, dimensions, prompt hash, extractor version, active flag | Immutable configuration fingerprint |
| `backups` | UUID, snapshot time, archive ID, manifest hash, state, pin expiry | Successful archive refers to a complete verified manifest |
| `audit` | Timestamp, correlation ID, principal/job ID, action, status | No document bodies or secret values |

Partition authorization by account and source, not by guessed identity from document text.
Use parameterized SQL and explicit transaction boundaries.
Application roles cannot create extensions, manage database roles, or bypass maintenance coordination.
Migrations use a separate local administrative operation.
The operator creates the database roles and their passwords. `migrate` sets no password.

### 8.2 Artifacts and identity

Artifacts are immutable, addressed by a SHA-256 content digest, and stored beneath the configured data root.
Use temporary files, flush data, atomically rename, then commit the database reference.
A failed database commit leaves an unreferenced blob for later garbage collection.
Never commit a database reference before the blob is durable.
Deduplication does not merge document identities, permissions, or original references.

Store captured originals or faithful API snapshots for all imported documents.
This makes the backup independent from later source deletion.
Store raw audio, downloaded photo bytes, sanitized mail snapshots, and raw Docs API snapshots.
Mail snapshots retain message content but exclude unrelated authentication headers and external resources.

Local audio identity uses the root ID and normalized relative path.
A same-root move may preserve identity when content matching is unique and verified.
Otherwise record a removal and an addition; never merge ambiguous duplicate recordings.

### 8.3 Message schemas

Use JSON Schema contracts with required fields and rejected unknown properties.
Typed implementation models must implement these contracts before connector code.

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

Evidence locators use a discriminated union.
Audio locators contain time ranges and recording-scoped speaker labels.
Docs locators contain tab IDs, structural indices, and heading paths.
Mail locators contain body part IDs and normalized character ranges.
Photo locators identify the image and optionally a verified region.
All normalized character ranges refer to an immutable version of extracted text.

### 8.4 Summaries and chunking

Chunk by structural boundaries, then split by the selected tokenizer limit.
Preserve transcript turns where possible and retain absolute time locators.
Use CHUNK_TOKENS (512 tokens) and CHUNK_OVERLAP (64 tokens).
The effective limit is the smaller of the chunk setting and the embedding model's verified context limit.
Count provider tokens separately from embedding tokens.

For long documents, summarize bounded groups, then reduce their summaries.
Carry evidence IDs through every reduction step.
Reserve output capacity before constructing each model request.
Validate returned evidence IDs against the input version.
Reject unsupported claims where evidence validation detects them; retain uncertainty markers for human review.
Automated validation cannot prove factual correctness; QAS-006 measures sampled support.

## 9. Deployment

[OPERATIONS.md](OPERATIONS.md) defines deployment and recovery instructions.
[Compose blueprint](../deployment/compose.example.yaml) shows the intended service boundary.
[CONFIGURATION.md](CONFIGURATION.md) defines dependency endpoints and placeholders.

The blueprint is not runnable until the image entrypoints and release lock exist.
Application source belongs in `src/` during implementation.
No runtime or dependency environment is created by task 1.

The image holds the code in `/app` and `dependencies.txt` beside it. It holds no part of maya-agent-kit.
Without a vault, the `env_file` of each role gives its secret variables.
A host with a vault mounts the vault at `/app/vault-rag_worker` (read-write) with `compose.override.yaml`.
The same file mounts `tools/auth` of maya-agent-kit at `/app/maya/tools/auth` (read-only).
`dependencies.txt` finds both folders in the image (layout: a clone inside the project).

| Selected dependency | Responsibility |
| --- | --- |
| Python | Typed application runtime |
| FastAPI and Uvicorn | Internal HTTP contracts and TLS-capable service hosting |
| Official MCP Python SDK | MCP lifecycle, tool schemas, and Streamable HTTP transport |
| Pydantic | Configuration and message validation with strict field handling |
| SQLAlchemy, asyncpg, and Alembic | Typed persistence, PostgreSQL connections, and schema migrations |
| HTTPX and google-auth | Bounded HTTP calls and Google access-token refresh |
| Python email parser and lxml | MIME handling and safe HTML text extraction |
| Pillow and pillow-heif | Photo decode, orientation correction, and supported image normalization |
| FFmpeg | Audio normalization and bounded upload parts |
| PostgreSQL client and Borg | Consistent database dumps and encrypted archives |

This table selects dependencies, not tested package versions.
Pin compatible releases in the implementation lock before the first image build.
Disable external entities, network resolution, active HTML, and decoder formats outside the source allowlist.
Apply pixel, byte, execution-time, and process-memory limits before processing untrusted content.

Verification phases use `tests/static/`, `tests/unit/`, `tests/functional/`, and `tests/qas/`.
Test artifacts belong only in the project's `.local_assets/` folder.
Run every phase even if an earlier phase fails; preserve each phase result.
Manual deployment checks are listed in OPERATIONS and VERIFICATION.

## 10. Architecture decisions

[ADL.md](ADL.md) records the applied choices under the user's automatic-choice authorization.
No separate ADR was requested.

| Choice | Reason | Alternative and tradeoff |
| --- | --- | --- |
| Integrated RAG with PostgreSQL | Atomic visibility, jobs, ACLs, and vectors share one database | Separate vector stores add synchronization and backup work |
| Database-backed jobs | Durable retries without another server | Redis or a queue service can scale further |
| Polling with reconciliation | No inbound Google webhook or public listener | Push notifications reduce polling but add infrastructure |
| Broker summaries, direct vision | Reuse existing routes without inventing broker image support | A future broker image contract can unify routing |
| Local-only model policy | Keep personal data on controlled machines by default | Cloud processing can improve quality but changes disclosure |
| Provisioned MCP tokens | Small LAN deployment without a new identity service | Full OAuth improves discovery and client compatibility |
| Borg from consistent snapshots | Encrypted recovery with deduplication | Live database-directory copies can be inconsistent |
| One image with separate backup role | Shared build with smaller backup mount authority | A single container would expose backups to the worker |

## 11. Open issues

These are deployment facts, not unresolved architectural choices.

- **MISSING:** actual target host memory, CPU allocation, primary disk size, and backup disk size ([#19](https://github.com/npstash/personal_workspace/issues/19)).
- **MISSING:** real source roots, account lists, Nextcloud folders, and Google project identifiers ([#20](https://github.com/npstash/personal_workspace/issues/20)).
- **MISSING:** verified diarization backend and long-recording capability ([#21](https://github.com/npstash/personal_workspace/issues/21)).
- **MISSING:** exact vision and embedding model IDs, digests, dimensions, and context limits ([#22](https://github.com/npstash/personal_workspace/issues/22)).
- **MISSING:** broker and OpenCode deployed API versions and enforced tool isolation ([#23](https://github.com/npstash/personal_workspace/issues/23)).
- **MISSING:** dedicated broker authorization boundary or an accepted operational trust boundary ([#24](https://github.com/npstash/personal_workspace/issues/24)).
- **MISSING:** release repository, immutable source commits, image digests, and certificate identity ([#25](https://github.com/npstash/personal_workspace/issues/25)).
- **MISSING:** operator-provisioned credential mappings, disk UUIDs, and offline recovery material ([#26](https://github.com/npstash/personal_workspace/issues/26)).
- **OPEN:** the container layout of the host rule for containers: each role runs as the user of `prepare.sh`, `HOME` is a tmpfs,
  and each XDG folder of the host user is mounted at the same path below `HOME`. The image holds no part of maya-agent-kit.
  A host with a vault mounts it with `compose.override.yaml`. Do this change after the work of ADR-20261115-service_split ([#27](https://github.com/npstash/personal_workspace/issues/27)).
- **OPEN:** the Compose files of section 9 give no file mount for a `<env>_FILE` secret, e.g. the TLS private key.
  A host adds this mount, or the vault mounts, with `compose.override.yaml`. The container layout change replaces this ([#28](https://github.com/npstash/personal_workspace/issues/28)).

All have explicit release gates in [PLAN.md](PLAN.md).
They do not prevent completion of task 1.

## 12. Default values

Defaults are defined once in [CONFIGURATION.md](CONFIGURATION.md).
Quality targets are defined once in [QAS.md](QAS.md).
