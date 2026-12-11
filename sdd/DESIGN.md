# Design — gustaw_rag_worker

## 1. Overview

The worker imports personal evidence and feeds an embedded local RAG service.
Authenticated agents retrieve evidence through MCP, with references to the original resources.

The worker includes the RAG backend because the requirements name no existing RAG product or API.
A replaceable RAG interface permits a later external backend without a change of the source connectors.

## 2. Architectural drivers

- Functional requirements: [SRS.md](SRS.md).
- Quality attributes: [QAS.md](QAS.md).
- Constraints:
  - Ubuntu Server on the target host. The worker shares compute with the audio and model services.
  - A configurable primary USB disk and a separate backup USB disk.
  - One application image. Dependency images can run separately.
  - MCP is the only LAN listener of this project.
  - Cloud model processing is opt-in. Direct Google source access is always permitted.
  - Source data can contain malicious instructions and sensitive personal information.

## 3. System context (C4 level 1)

System boundary: the application container, the backup container and the PostgreSQL container are inside the system.
The source systems, the model services, the Agent Broker and the credential daemon of the host are outside.

```mermaid
flowchart LR
    O[Operator<br/><i>person</i>] -->|local CLI through Docker| R[gustaw_rag_worker<br/><i>this system</i>]
    A[LAN agents<br/><i>external system</i>] -->|authenticated MCP, HTTPS| R
    R -->|reads files| F[Phone recording storage<br/><i>external system</i>]
    R -->|reads photos, WebDAV HTTPS| N[Nextcloud AIO<br/><i>external system</i>]
    R -->|OAuth and read-only APIs, HTTPS| G[Gmail and Google Docs<br/><i>external system</i>]
    R -->|audio, multipart HTTP| T[Local audio service<br/><i>external system</i>]
    R -->|commands and events, HTTPS and SSE| B[Agent Broker<br/><i>external system</i>]
    R -->|vision and embeddings, HTTP| L[Local model services<br/><i>external system</i>]
    R -->|reads secrets, Unix socket| K[Credential daemon of maya-auth<br/><i>external system</i>]
    R -->|encrypted archives, mounted filesystem| U[Backup USB disk<br/><i>external system</i>]
```

- **Operator:** configures accounts, storage, model routes and backups, and runs the local commands.
- **LAN agents:** search the authorized collections through MCP.
- **Source systems:** give recordings, photos, mail and documents. The worker only reads them.
- **Agent Broker:** runs the summaries on a local tool-free agent profile.
- **Local model services:** give vision and embeddings.
- **Credential daemon:** gives the secrets of the vault of the configuration.
- **Backup USB disk:** holds the Borg repository.

The worker does not start, stop or configure the Agent Broker, OpenCode or Nextcloud.
An original resource link does not give access to the source system.

## 4. Containers (C4 level 2)

```mermaid
flowchart TB
    A[LAN agent] -->|MCP, HTTPS| API
    subgraph APP[Application container<br/><i>Python image</i>]
        API[MCP gateway process] -->|HTTP, container loopback| RAG[RAG service process]
        W[Worker process] -->|HTTP, container loopback| RAG
        W -->|atomic file writes| S[(Immutable artifact store)]
    end
    RAG -->|SQL, private Docker network| DB[(PostgreSQL with pgvector)]
    W -->|SQL, queue and source state| DB
    subgraph BK[Backup container<br/><i>same image</i>]
        B[Backup scheduler and Borg] -->|reads pinned artifacts| S
    end
    B -->|SQL, snapshot and maintenance lock| DB
    B -->|encrypted archive, filesystem| USB[(Backup USB disk)]
    W -->|outbound requests| E[Source and model dependencies]
    RAG -->|query embeddings| E
```

- **Application container:** runs the MCP gateway, the RAG service and the worker. Typed Python, FastAPI, Uvicorn and the MCP Python SDK.
  A small supervisor stops the container when a required process stops.
  The Docker restart policy starts it again. Database leases recover the unfinished work.
- **PostgreSQL with pgvector:** keeps the source state, the jobs, the authorization data and the retrieval index.
  pgvector gives the vectors. PostgreSQL text search gives the lexical retrieval.
- **Backup container:** runs the backup scheduler with Borg. It has no listener and no model secret.
  It reads the artifacts and writes its staging folder and the backup repository.
  The application container cannot mount or delete the backup repository.
- **Artifact store:** keeps the immutable content-addressed blobs on the primary disk.

## 5. Components (C4 level 3)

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
    K[Credentials] --> C
    K --> M
    K --> E
    K --> G
```

- **Scheduler:** polls the sources fairly, reconciles the inventories, renews the leases and schedules repairs.
- **Source connectors:** give normalized source events and explicit cursor proposals. See section 6.2.1.
- **Stage executor:** runs bounded stages and saves immutable outputs before it completes a stage.
- **Extraction adapters:** normalize mail, Docs, images and timestamped audio.
- **Model router:** applies the local and cloud policy and validates the model capabilities. See section 6.2.3.
- **RAG publisher:** prepares chunks and embeddings and publishes a coherent version.
- **Retrieval engine:** applies the grants, combines lexical and vector results and makes citations.
- **Credentials:** gives each secret by its logical name from the credential store of maya-auth. See section 6.2.4.
- **Artifact repository:** stores content-addressed blobs and manifests with atomic writes.
- **Local CLI:** manages jobs and maintenance without an administration HTTP listener. See section 6.1.3.

### 5.2 Backup

- **Backup coordinator:** makes a database dump and an immutable artifact manifest. See section 7.5.
  It pins the referenced artifacts against garbage collection until the archive is complete.
- **Borg adapter:** manages the encryption, the integrity checks, the retention and the archive status.
- **Storage checker:** checks the disk identity of the primary and the backup roots before each write.

## 6. Interfaces

### 6.1 Container interfaces

| Container | Operation | Description |
| --- | --- | --- |
| Application | MCP tool `search` | Ranked authorized excerpts with citations. See section 6.1.1 |
| Application | MCP tool `read_document` | Bounded authorized extracted text of one document |
| Application | MCP tool `get_source` | The original reference of one document |
| Application | MCP tool `source_status` | The freshness of the authorized sources |
| Application | Internal RAG HTTP API | Staging, publication, hiding, search and read. See section 6.1.2 |
| Application, backup | Local commands | Service roles and maintenance commands. See section 6.1.3 |

#### 6.1.1 MCP endpoint

The gateway serves MCP_PATH (`/mcp`) with Streamable HTTP and TLS.
The protocol baseline is MCP_PROTOCOL (`2025-11-25`). The SDK negotiates compatible versions.
POST supports the initialization, the notifications, `tools/list` and `tools/call`.
GET returns the method error of the transport, because the server gives no event stream.
The responses are stateless JSON. A session identifier is not a credential.
See the [MCP transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports).

Each request needs a provisioned opaque bearer token.
The gateway maps the digest of the token to a principal, its permissions, its expiry and its revocation state.
TLS protects the token in transport. A constant-time comparison protects the token check.
The worker makes no token. The operator makes each token and gives it as a secret.
`principal create` reads the token through the credentials and stores only its SHA-256 digest.
It rejects a token shorter than MCP_TOKEN_MIN_CHARACTERS (43 characters).

The token profile is not a complete MCP OAuth authorization server.
A client must support a configured Authorization header and the local certificate authority.
A client that supports only OAuth discovery is not supported.
A later OAuth profile must apply the [MCP authorization specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization).

The gateway checks Host and Origin against the configured allowlists.
It accepts a request without Origin from an authenticated client.
It returns HTTP forbidden for an Origin that is not in the allowlist.
It rejects a token in a URL. It permits no CORS and follows no redirect.
It limits each request to MCP_REQUEST_BYTES (1048576 bytes) and MCP_REQUEST_TIMEOUT (60 s).
It limits each principal to MCP_REQUEST_RATE (60 requests/minute) and MCP_CONCURRENT_REQUESTS (2 requests).

| Tool | Input | Result |
| --- | --- | --- |
| `search` | Query text, optional source, account and date filters, limit, opaque cursor | Ranked excerpts, citations, next cursor, retrieval mode, freshness |
| `read_document` | Document ID, optional version ID, offset, bounded length | Authorized extracted text, summary, evidence locators, warnings |
| `get_source` | Document ID | Original URI or file name, source account, revision, source availability |
| `source_status` | Optional authorized source IDs | Last successful scan, lag, degraded stages; no secret and no dependency address |

No tool can import, delete, run shell commands or change the configuration.
The input schemas reject unknown properties, oversized strings, malformed dates and invalid enum values.
The messages use UTC timestamps with explicit offsets.
User filters only restrict the server permissions. They never replace them.
A denied document ID gives the same public result as an absent document ID.
`read_document` returns a maximum of READ_MAX_CHARS (16000 characters).
`search` returns SEARCH_LIMIT (10 results) by default and a maximum of SEARCH_MAX_LIMIT (50 results).

An error has a stable code, a safe message, the retryability and an opaque correlation ID.
The codes include `invalid_argument`, `not_found`, `rate_limited`, `dependency_unavailable` and `stale_cursor`.
An authentication failure gives an HTTP authentication error before the tool dispatch.

#### 6.1.2 Internal RAG service

The RAG service binds only the container loopback at RAG_BIND (`127.0.0.1:8081`).
It has no Docker port mapping.

| Operation | Contract |
| --- | --- |
| `PUT /internal/versions/{version_id}` | Idempotent staging of a document manifest and validated chunk records |
| `POST /internal/versions/{version_id}/publish` | Atomic replacement of the visible version, if its source generation is current |
| `POST /internal/documents/{document_id}/hide` | Idempotent tombstone with a reason and a source generation |
| `POST /internal/search` | Principal context, query, bounded filters and pagination |
| `GET /internal/documents/{document_id}` | Authorized bounded content read |
| `GET /internal/health` | Local liveness and readiness without content |

Only the gateway or the local CLI gives the principal context.
The service checks the authorization again in the database queries.
The worker can publish content. It cannot create caller permissions.
An external RAG adapter must keep the publication, authorization, deletion and citation semantics.
Reject an adapter that cannot keep them.

#### 6.1.3 Local commands

The operator runs each command with `python -m gustaw_rag_worker <command>` in a container of the image.
In the project folder, `./run.sh <command>` runs the same command. `--help` lists the commands and the options.
The default configuration path is `/run/config/config.json`. `--config` selects another file.
A failure writes only the error class and returns the exit status 1.

| Command | Description | Secrets that the process reads |
| --- | --- | --- |
| `serve` | Starts the processes `internal`, `worker` and `mcp` and supervises them | None |
| `internal`, `worker`, `mcp` | Runs one service process. `worker --once` runs one discovery and processing cycle | The secrets of the `app` role |
| `config validate` | Validates the configuration for the production role and writes `{"configuration": "valid"}` | None |
| `doctor` | Writes the configuration fingerprint and the state of the capability file | None |
| `health --local` | Checks the internal health endpoint | None |
| `storage-check` | Checks the identity of the primary disk and of the database volume | None |
| `migrate` | Restricts the existing database roles and makes the schema | The secret of `--admin-secret` |
| `principal create`, `principal revoke` | Registers a principal with a given token, or revokes it | The secret of `--admin-secret`; `create` also the secret of `--token-secret` |
| `status`, `sources pause`, `sources resume`, `jobs retry`, `reindex` | Local maintenance | `database.password_secret` |
| `backup-init`, `backup-now`, `backup-scheduler`, `backup-status`, `backup-list` | Backup operations | The secrets of the `backup` role |
| `restore` | Isolated restore. Needs `--isolated`, `--archive`, `--target` and `--restore-config` | `backup.passphrase_secret`, and `database.password_secret` of the restore configuration |

The `app` role reads the secrets of the database, the TLS key, the cursor key, and the enabled sources and model routes.
The `backup` role reads only `database.backup_password_secret` and `backup.passphrase_secret`.
No command writes, creates, generates, rotates or stores a secret.
A destructive restore or purge needs the confirmation of a local operator at execution time.

### 6.2 Component interfaces

| Component | Interface | Used by |
| --- | --- | --- |
| Source connectors | Scan pages with cursor proposals, and fetch of a stable revision. See section 6.2.1 | Scheduler, stage executor |
| Audio adapter | Transcription with timestamps and speaker turns. See section 6.2.2 | Stage executor |
| Model adapters | Summary, vision and embedding requests under the data policy. See section 6.2.3 | Stage executor, retrieval engine |
| Credentials | The value of a secret by its logical name. See section 6.2.4 | Connectors, model adapters, gateway, repository, backup coordinator |
| Artifact repository | Put and get of immutable blobs by digest | Stage executor, backup coordinator |
| Database repository | Events, jobs, versions, grants and snapshots | All processes |

#### 6.2.1 Source connectors

| Source | Interface and behaviour |
| --- | --- |
| Local audio | Read-only mounted roots; a periodic walk |
| Nextcloud | `PROPFIND` with bounded depth; `GET` with an ETag check through WebDAV |
| Gmail | `users.getProfile`, `messages.list/get` and `history.list`; read-only OAuth scope |
| Google Docs | Drive `files.list/get`, `changes.getStartPageToken/list`; Docs `documents.get` |

Nextcloud uses a dedicated account with read permissions and an app password.
The worker never reads the AIO database or its managed data folder.
`oc:fileid` is the identity. The ETag is the revision hint.
The worker stores the WebDAV path and the Nextcloud file link.
A rename changes the locators and keeps the identity.
A server without stable file IDs uses the path as identity and reports this limitation.
See [Nextcloud WebDAV](https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/basic.html).

Gmail uses the message ID as identity, in the scope of the configured account ID.
The connector decodes the MIME bodies. It prefers plain text, else safely extracted HTML text.
It keeps the subject, the sender and recipient fields, the dates, the thread ID and the RFC Message-ID.
It fetches no remote image and no link. It records attachment metadata and imports no attachment content.
The browser locator is `https://mail.google.com/mail/u/?authuser=<account>#all/<message-id>`.
The result also gives the account, the Gmail ID and the RFC Message-ID, because the browser routing can change.
The default filter excludes trash and spam.
The connector filters history events locally, because the history list applies no search query.

Google Docs uses the Drive file ID as identity, not the title.
The connector includes the readable native Google Docs of the configured accounts, without trashed files.
A shared drive needs an explicit drive ID and the related Drive API parameters.
The connector reads each tab with `includeTabsContent=true`, also nested tabs.
It keeps the structural positions and the tab IDs in the evidence locators.
It records embedded images and unresolved content as extraction warnings.
It uses the native Docs URL, with a tab locator when available.
See [Docs tabs](https://developers.google.com/workspace/docs/api/how-tos/tabs).

Each Google account has its own OAuth authorization, cursors, quotas and failures.
The requested scopes are Gmail read-only, Drive metadata read-only and Docs read-only.
Do not use service accounts for consumer Gmail accounts.
The operator gets the OAuth client and the refresh token of each account outside the worker.
The worker reads them as given secrets. It has no consent command and no OAuth callback listener.
Access tokens stay in memory. The connector refreshes them before expiry.
The worker never stores a refresh token.
If the authorization gives a replacement refresh token, the worker blocks that account.
The operator then replaces the given refresh token and restarts the worker.
`invalid_grant` blocks the account. The connector does not repeat the refresh.
See [Google native-app OAuth](https://developers.google.com/identity/protocols/oauth2/native-app).

A connector limits each object to SOURCE_MAX_BYTES (33554432 bytes).
It limits each response to the total time HTTP_TIMEOUT (60 s).
It keeps a finite `Retry-After` delay and discards a delay that is not finite.

#### 6.2.2 Audio adapter

The adapter sends a multipart `POST /v1/audio/transcriptions` with `response_format=verbose_json`.
The Gustaw profile sends `speakers=diarize` and `preferences=background,quality`.
These fields are extensions. A generic OpenAI-compatible service does not give them.
The adapter reads `dialogue`, `speakers_status`, the segment timestamps and the warnings.
A speaker label is valid only in its recording. It is not a personal identity.

Probe the upload limits and the response fields before you enable the profile.
The adapter normalizes and splits a long file below AUDIO_PART_BYTES (24000000 bytes).
It keeps AUDIO_OVERLAP (2 s) between neighbour parts and keeps the absolute time offsets.
Without speaker alignment across parts, it adds the part ID to each speaker label.
It never merges equal labels of independent responses without evidence.
It stores the original audio unchanged. The normalized parts are temporary.
It limits each request to AUDIO_TIMEOUT (14400 s).

The optional async Gustaw API can lose jobs when the service restarts.
The adapter persists the remote job ID and polls its state.
It queues the job again from the original when the remote job is missing.
A synchronous retry can repeat the upstream computation. The publication stays idempotent.

An unavailable diarizer gives `blocked_capability` for the complete version.
With ALLOW_INCOMPLETE_DIARIZATION (false) set to true, the worker publishes incomplete transcripts.
Such a result shows `diarization_incomplete`. It does not satisfy the full audio release check.

#### 6.2.3 Model adapters

The default text summary route is the Agent Broker with a dedicated local-only agent profile.
The adapter creates an isolated session through `/agents/{agent}/sessions`.
It connects the event stream before it posts `/commands`.
It persists the session and command IDs. It deletes the session after it stores a validated result.
The broker deduplicates only its last command.
After an unclear delivery, the adapter reads the session state and the results before a retry.

The broker has one privileged shared account. It has no authorization boundary for each agent.
Use a dedicated broker instance or a gateway policy for production isolation.
Never give this credential to the summary model.

Direct OpenCode is an optional adapter. It supports the v1 session API.
Its model identifier has the provider/model syntax.
Use the OpenAPI contract of the deployed server. It is not the OpenAI chat completion API.
Verify the contract before you enable the broker route or the OpenCode route.
See [OpenCode server](https://opencode.ai/docs/server/).

Vision uses direct local OpenAI-compatible requests to LM Studio.
The adapter sends normalized image bytes, not a URL.
A text-only model cannot satisfy the vision requirement.
Probe the image understanding with a fixture. A successful HTTP response alone is not sufficient.

Embeddings use Ollama `/api/embed` with truncation off.
The adapter rejects unexpected dimensions and values that are not finite.
Each embedding profile stores the model digest, the dimensions, the tokenizer profile and the normalization policy.
See [Ollama embeddings](https://docs.ollama.com/api/embed).

Cloudflare GLM and broker Claude are optional cloud routes.
Their availability, model identity, quotas and image support are deployment inputs.
The cloud routes stay disabled while MODEL_CLOUD_ALLOWED (false) is false.
A cloud route also needs a positive daily request cap. CLOUD_REQUEST_CAP (0 requests/day) keeps it disabled.
The request counters persist on the primary disk.
A local failure never enables cloud processing.
The cloud policy applies to queries, source text, images, summaries and diagnostic payloads.
Each session disables tools, shell access, file access, web access and MCP calls.
The worker rejects a route that cannot apply this isolation.
The adapters follow no redirect. An error never contains the upstream response body.

The operator records the verified capabilities in `capabilities.json` beside the configuration.
Each route entry holds the endpoint, the model, the local flag, the expiry, the context limit and the capabilities.
The file also holds the configuration fingerprint that `doctor` gives.
The worker rejects an expired, missing or mismatched capability, and a changed configuration.

#### 6.2.4 Credentials

The worker reads each secret through the credential store of maya-auth.
Each process makes one store with `CredentialStoreFactory.default(socket=credentials.socket)`.
At its start, the process reads the secrets of its command in the one preload of the store.
Section 6.1.3 lists the secrets of each command.
The `restore` command preloads the secrets of both configurations in the same preload.
The store asks its sources in this order: the credential daemon at the socket, the vault, the environment.
The environment source reads the variable `env`, or the file of the variable `<env>_FILE`.
The preload removes these variables. Thus the child processes do not get the secrets.

`Secrets.get_secret(name)` gives the value of the logical secret `name` of `credentials.secrets`.
It reads the preloaded value with the vault, the system and the key of that secret.
A missing secret raises `SecretNotFoundError` at the preload, and the process stops.
A name that the configuration does not give raises `CredentialStoreError`.
An error message never contains a secret value.
The worker never writes, creates, generates, rotates or stores a secret.

A secret is never in a Compose interpolation, a build argument, an image layer or a command argument.
TLS private keys exist only in process memory or in a private memory file of the process.
Borg gets its passphrase through a protected file descriptor, never in an argument or a variable.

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
    W->>D: Commit events, jobs and next cursor together
    W->>D: Claim leased job with fencing token
    W->>S: Fetch stable revision
    W->>M: Extract or summarize under allowed policy
    M-->>W: Structured output
    W->>W: Validate and persist immutable artifacts
    W->>R: Stage version and embeddings
    R->>D: Publish if source generation still matches
    W->>D: Complete job with lease fencing check
```

The event durability and the extraction progress are separate.
A source cursor advances after the durable event insert, not after the model completion.
A cursor transaction fails if the jobs or explicit terminal exclusions cannot represent a full page.
A unique event key and upserts make a page replay safe.

For the first Gmail import, the connector captures a history marker before the inventory scan.
After the scan, it reads the history from that marker. This closes the window of concurrent changes.
An expired marker starts a new reconciliation. It does not permit a mass deletion.
See [Gmail synchronization](https://developers.google.com/workspace/gmail/api/guides/sync).

For Drive, the connector captures a start token before the inventory and reads the changes after it.
It persists each continuation token with its events.
It adopts the final start token only after the final page commits.
See [Drive changes](https://developers.google.com/workspace/drive/api/guides/manage-changes).

A local file must keep its size and modification time for FILE_STABLE_WINDOW (60 s).
The connector hashes the file in the final read and compares the metadata before and after that read.
It rejects symlinks and files that change during the read.
For Nextcloud, it retries a changed ETag and never publishes mixed content.
For Docs, it compares the Drive metadata before and after the extraction and retries a change.
Metadata cannot prove a source snapshot in all races. Periodic reconciliation repairs missed edits.

A failed or incomplete scan cannot mark unseen items as deleted.
A deletion needs an explicit source event, or absence in MISSING_SCANS (2 scans) complete scans.
A missing local root or a wrong disk identity pauses the source and makes no deletion events.
A confirmed access-denied response hides the item immediately.
An account authorization failure hides the collection of that account until the authorization is back.
A network error keeps the last authorized snapshot and shows its age.
After SOURCE_ACCESS_TTL (86400 s), the worker hides the collection until an access check succeeds.

The worker polls each source every POLL_INTERVAL (300 s).
It makes a complete inventory every RECONCILE_INTERVAL (86400 s).
It stops new fetches below MIN_FREE_BYTES (10737418240 bytes) of free space on the primary disk.

### 7.2 Stage states and retries

The normal stage order is `discovered -> fetched -> extracted -> summarized -> embedded -> published`.
Each stage has the state `pending`, `leased`, `retry_wait`, `blocked_capability`, `blocked_auth`, `dead_letter` or `done`.

A claim lasts JOB_LEASE (120 s). The worker renews it every LEASE_RENEW (30 s).
Each lease renewal has a fencing token. An expired holder cannot publish or complete a job.
Long remote calls renew the leases independently of the response reads.
The worker retries timeouts, quota errors and server errors with jitter.
The delay starts at BACKOFF_INITIAL (5 s) and grows to a maximum of BACKOFF_MAX (900 s).
A `Retry-After` value can delay a retry beyond BACKOFF_MAX (900 s).
Permanent schema errors and unsupported types go to a visible terminal state.
A credential failure blocks the account and does not use its retry budget.

JOB_ATTEMPTS (6 attempts) includes the first attempt.
After the last attempt, the job goes to `dead_letter`. The operator can retry it.
Separate source queues and a fair scheduler prevent that a large mailbox blocks the recordings.
The worker runs WORKER_CONCURRENCY (2 jobs) and MODEL_CONCURRENCY (1 request) in parallel.
Discovery stops when the queue holds QUEUE_HIGH_WATER (10000 jobs).
The repository saves the excess events of an accepted page with its continuation cursor.
It admits these events when the queue has space.
A recovering source can process jobs while retrieval keeps its evidence hidden.
A complete fresh scan restores the visibility in the transaction that commits its changes.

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

Retrieval uses multilingual embeddings and the PostgreSQL `simple` text-search configuration.
This supports mixed Polish and English text.
Vector search is exact inside the authorized partitions. Approximate indexing is a later performance option.
See [pgvector](https://github.com/pgvector/pgvector).

The engine takes CANDIDATE_LIMIT (100 candidates) from each channel.
It combines the vector and lexical rankings with reciprocal rank fusion and RRF_K (60).
It searches the extracted evidence and the summaries separately. It prefers source evidence for citations.
An inferred summary never replaces an original excerpt without an explicit synthetic-evidence label.
Without embeddings, the engine returns lexical results with `retrieval_mode=lexical_degraded`.
It never compares vectors of different embedding profiles.
It breaks ties by ID. A signed cursor binds the principal, the filters and the index generation.
A changed generation makes the cursor invalid. The engine does not skip results silently.

### 7.4 Reindex and removal

The worker builds a new processing or embedding profile beside the active profile.
It verifies the corpus coverage and the quality before it activates the profile in one transaction.
It keeps the previous profile for OBSOLETE_RETENTION (7 days).
A deletion or a grant change wins over an older processing job through the source generation check.
The worker removes visible chunks immediately.
It deletes unreferenced artifacts after the retention and the backup pins permit it.
Backups keep historical content until their retention ends.

### 7.5 Backup

The project owns a dedicated Borg repository on the backup disk.
It does not use the Nextcloud AIO repository or its key.
The repository uses BORG_ENCRYPTION (`repokey-blake2`) with the pinned stable Borg release.

The coordinator makes a consistent snapshot in this order:

1. Get the database maintenance lock and pause new publication transactions.
2. Wait until the active publication transactions finish.
3. Stop the artifact garbage collection and capture the manifest of the referenced artifacts.
4. Export the repeatable-read snapshot that selected the artifact manifest.
5. Run the matching `pg_dump` client with that exported snapshot.
6. Keep the exporting transaction open until the dump is complete.
7. Save the dump, the manifest, the release lock and the hashes in the staging folder.
8. Record durable pins for each referenced artifact.
9. Release the publication lock after the complete snapshot set is durable.
10. Archive the snapshot set and the pinned artifacts with Borg.
11. Verify the new archive and record its completion time.
12. Release the artifact pins after a successful archive.

Source scans and model calls continue during the snapshot. Their publication commits wait.
The coordinator copies the SQLite database of the cloud request counters with an online snapshot.
It copies each broker session and result file under its command lock.
It never archives live PostgreSQL data files.
It never removes pinned blobs after a failed archive.
After a coordinator failure, inspect the staging manifest and the pin state before cleanup.
An expired pin needs a verified orphan check, not blind deletion.

The scheduler makes a backup every BACKUP_INTERVAL (86400 s), and a catch-up backup after a missed interval.
Retention keeps KEEP_DAILY (7 archives), KEEP_WEEKLY (4 archives) and KEEP_MONTHLY (6 archives).
It applies only to ARCHIVE_PREFIX (`gustaw_rag_worker-`).
Prune runs only after a successful new archive and its verification. Compact runs after a successful prune.
The scheduler checks the repository and the archives every BACKUP_CHECK_INTERVAL (7 days).
A failed backup keeps the earlier archives, runs no prune and reports a stale recovery point.
See [Borg create](https://borgbackup.readthedocs.io/en/stable/usage/create.html) and [Borg prune](https://borgbackup.readthedocs.io/en/stable/usage/prune.html).

Each backup subprocess has the deadline BACKUP_COMMAND_TIMEOUT (3600 s).
Its output is limited to BACKUP_OUTPUT_MAX (1048576 bytes).
The artifact copy uses blocks of BACKUP_COPY_BLOCK (1048576 bytes).

### 7.6 Restore

`restore` extracts an archive into an empty target, never over the only remaining dataset.
It rejects a target that overlaps the production paths, and the production database.
It verifies the archive integrity before the extraction.
It restores the database dump into the database of the restore configuration.
It checks the manifest hashes and each active artifact reference.
It invalidates the leases and resets the unfinished jobs to a recoverable state.
It revokes the restored MCP principals and hides the sources until a new access check.
It writes the `.paused` marker into the target. Recovery readiness stays false.

### 7.7 Faults

| Failure | Behaviour |
| --- | --- |
| Primary disk absent or wrong identity | Stop writes and readiness; make no source-removal events |
| Backup disk absent | Continue the imports; mark the backup stale and skip prune |
| Low disk space | Stop new fetches, keep durable work and report the filesystem |
| Google authorization revoked | Block the account and hide its collection |
| Rate or quota limit | Apply the server delay and keep the source fairness |
| Model unavailable | Retry the allowed local routes or wait; never enable cloud |
| Diarization unsupported | Block complete audio publication; show the capability gap |
| Corrupt artifact | Quarantine its version; restore or fetch it again |
| Database unavailable | Stop publication and cursor commits; recover jobs after reconnection |
| Backup integrity failure | Keep older archives; suppress retention and report failed recovery readiness |
| Source parser attack | Reject the object with a redacted terminal error; continue other work |
| Secret missing at start | Stop the process with the error class only |

## 8. Data model

### 8.1 Relational state

The schema is DB_SCHEMA (`rag`). The configuration lists the table names.
Identifiers from sources are text. The worker does not convert them to numbers.

| Entity | Key and significant fields | Invariants |
| --- | --- | --- |
| `accounts` | Account UUID, connector, subject, status, last access check | The configured account identity must match the OAuth subject |
| `sources` | Source UUID, account UUID, root or query, cursor JSON, scan epoch, status | A cursor belongs to one source configuration revision |
| `documents` | UUID, source UUID, native ID, locator JSON, source generation, active version, tombstone | Unique source UUID and native ID |
| `versions` | UUID, document UUID, source revision, content hash, processing profile, artifact manifest, state | Unique document revision and processing profile |
| `chunks` | Version UUID, ordinal, text, evidence locator, token count, lexical vector | Unique version and ordinal |
| `embeddings` | Chunk key, embedding profile UUID, vector | One finite vector with the declared dimension of the profile |
| `jobs` | UUID, event key, stage, attempt, lease owner, expiry, fencing token, error code | One logical stage job for each version and profile |
| `events` | Source UUID, event key, revision, action, cursor epoch | Durable deduplication of source events |
| `principals` | UUID, token digest, expiry, enabled flag | No plaintext bearer token |
| `grants` | Principal UUID, account or source selector, permissions | Default deny; no global implicit grant |
| `profiles` | UUID, model digest, dimensions, prompt hash, extractor version, active flag | Immutable configuration fingerprint |
| `backups` | UUID, snapshot time, archive ID, manifest hash, state, pin expiry | A successful archive refers to a complete verified manifest |
| `audit` | Timestamp, correlation ID, principal or job ID, action, status | No document bodies and no secret values |

The authorization partitions are the account and the source, never an identity from the document text.
The SQL is parameterized, with explicit transaction boundaries.
The application roles cannot create extensions, manage database roles or bypass the maintenance lock.
The operator creates the database roles and their passwords. `migrate` sets no password.
The worker deletes audit records after AUDIT_RETENTION (30 days).

### 8.2 Artifacts and identity

Artifacts are immutable. A SHA-256 content digest addresses each one below the data root.
The worker writes a temporary file, flushes it, renames it atomically, then commits the database reference.
A failed database commit leaves an unreferenced blob for the garbage collection.
The worker never commits a database reference before the blob is durable.
Deduplication does not merge document identities, permissions or original references.

The worker stores the original or a faithful API snapshot of each imported document.
Thus the backup does not depend on a later source deletion.
It stores raw audio, photo bytes, sanitized mail snapshots and raw Docs API snapshots.
A mail snapshot keeps the message content. It removes unrelated authentication headers and external resources.
The photo decoder rejects images above IMAGE_MAX_PIXELS (40000000 pixels).

The identity of local audio is the root ID and the normalized relative path.
A move in the same root can keep the identity when a unique content match is verified.
Else the worker records a removal and an addition. It never merges ambiguous duplicate recordings.

### 8.3 Message schemas

The messages are typed contracts with required fields. They reject unknown properties.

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

The evidence locators are a discriminated union.
Audio locators hold time ranges and speaker labels of the recording.
Docs locators hold tab IDs, structural indices and heading paths.
Mail locators hold body part IDs and normalized character ranges.
Photo locators identify the image and optionally a verified region.
Each normalized character range refers to an immutable version of the extracted text.

### 8.4 Summaries and chunking

The worker chunks by structural boundaries, then splits by the tokenizer limit.
It keeps transcript turns where possible and keeps the absolute time locators.
It uses CHUNK_TOKENS (512 tokens) and CHUNK_OVERLAP (64 tokens).
The effective limit is the smaller of CHUNK_TOKENS and the verified context limit of the embedding model.
It counts provider tokens separately from embedding tokens.

For a long document, the worker summarizes bounded groups, then reduces their summaries.
Each reduction step keeps the evidence IDs.
A summary has a maximum of SUMMARY_OUTPUT_TOKENS (512 tokens).
The worker reserves output capacity before it makes each model request.
It validates the returned evidence IDs against the input version.
It rejects unsupported claims that the evidence validation finds. It keeps the uncertainty markers.
Automated validation cannot prove factual correctness. QAS-006 measures the sampled support.

### 8.5 Configuration

The configuration is one JSON file. The application reads it read-only at `/run/config/config.json`.
The validation rejects unknown fields, duplicate identities and unsafe paths.
It needs explicit source IDs, account IDs and provider selections.
The worker validates the configuration before it reads secrets or contacts sources.
The production validation rejects placeholder markers in the required values of the enabled functions.
A disabled optional dependency can keep placeholder values.
A configuration file holds no secret value.

The section `credentials` gives the place of each secret:

```json
"credentials": {
  "vault": "<vault name>",
  "socket": "<absolute path of the credential daemon socket>",
  "secrets": {
    "<logical name>": {"system": "<system>", "key": "<secret key>", "env": "<VARIABLE>"}
  }
}
```

- `vault`: the name of the vault. It must not be empty.
- `socket`: the absolute path of the socket of the credential daemon of maya-auth.
- `secrets`: a map of logical secret names to their place. Each field is required.
  `system` is the system in the vault, `key` is the secret key of that system, `env` is the environment variable.
  A system with more than one key gives more than one secret.

Each configuration key that needs a secret gives its logical name, e.g. `database.password_secret`.
The production validation checks that `credentials.secrets` gives each secret of the role.
Each environment variable starts with `GUSTAW_RAG_WORKER_`.

| Configuration key | Secret |
| --- | --- |
| `database.password_secret` | Password of the application database role |
| `database.backup_password_secret` | Password of the backup database role |
| CLI option `--admin-secret` | Password of the administrative database role |
| `mcp.tls_private_key_secret` | TLS private key of the MCP endpoint |
| CLI option `--token-secret` | Bearer token of an MCP principal |
| `rag.cursor_key_secret` | Signing key of the search cursors |
| `sources.nextcloud.username_secret`, `app_password_secret` | Nextcloud user name and app password |
| `client_id_secret`, `client_secret_secret`, `refresh_token_secret` of a Google account | OAuth client and refresh token |
| `models.broker.username_secret`, `password_secret` | Agent Broker login |
| `models.opencode.username_secret`, `password_secret` | OpenCode login |
| `models.lm_studio.api_key_secret` | LM Studio API key |
| `models.ollama.api_key_secret` (optional) | Ollama API key |
| `audio.api_key_secret` (optional) | Audio service API key |
| `backup.passphrase_secret` | Borg passphrase |

### 8.6 Backup data

| Data | Backup handling |
| --- | --- |
| PostgreSQL state | Consistent logical dump, schema migration version, role definitions without plaintext passwords |
| Cloud quotas | Online SQLite snapshot of the request counters |
| Broker progress | Each session and result file, copied under its command lock |
| Original captures | Immutable audio, photo, mail and Docs snapshots of the snapshot manifest |
| Derived data | Extracted text, speaker turns, summaries, chunks, vectors, model profile data |
| Configuration | Non-secret configuration, release lock, certificates, source manifests |
| Audit and job state | Audit records, cursors, jobs, sanitized status |
| Secrets | Not in the archive. The vault or the store of the operator keeps them |
| Model binaries and build caches | Not in the archive. Restore them from pinned sources |
| Temporary files and incomplete downloads | Not in the archive. The durable jobs make them again |

The source servers keep their own complete backups.
The archive holds imported content, not unimported mail or the complete Nextcloud installation.
Broker sessions are temporary. The recovery does not depend on them.

## 9. Deployment

### 9.1 Target environment

The target host runs Ubuntu Server with Docker Compose.
Containers run the application, the database and the backup role.
Systemd and the mount services of the host order the disk mounts before the startup.

Mount the primary and the backup disk by filesystem UUID, not by device name.
Use a Linux filesystem with reliable permissions and atomic rename.
The two mounts must be on different physical disks.
Give the app, PostgreSQL and backup folders separate owners.
The recordings are read-only for the application.
The host unit that starts Compose requires both mounts, with `RequiresMountsFor` and a mount identity check.
This prevents PostgreSQL from writing into an empty host folder when a USB disk is absent.
The long bind syntax with `create_host_path: false` is an additional check.
Each primary and backup root holds the marker file `.gustaw-rag-worker-storage` with its configured marker string.
The backup staging folder is on the primary disk.
Keep the database files on the primary disk. A failed hardware target can move them to internal storage.
Such a move is a configuration change with a fresh backup and restore check.

### 9.2 Network

Only the app service publishes a port: MCP_PORT (8443 TCP) on LAN_BIND_IP.
The application terminates TLS in its container.
The host firewall permits only the LAN client range LAN_ALLOWED_CIDR.
Docker forwarding rules need their own check; a general host firewall rule does not cover them.
PostgreSQL uses an internal Docker network without published ports.
The backup service has only the internal database network and no listener.
The application also has an outbound network for Google and the approved model endpoints.
No container uses host networking, the privileged mode or the Docker socket.

`host.docker.internal` maps to the Linux host gateway.
It cannot reach a dependency that listens only on the host loopback.
Attach a containerized dependency to a private Docker network and use its service name.
Bind a host-native dependency to a dedicated Docker bridge address and restrict it to the app subnet.
Do not change the bind address of an existing service during deployment.
LM Studio on another machine is a permitted outbound LAN dependency.
On an untrusted LAN segment, use a verified TLS frontend or an encrypted tunnel.
Google, broker and Nextcloud connections verify the TLS certificates. Never disable the verification.

### 9.3 Containers and Compose

The Compose file of the project defines the services `app`, `db`, `storage-check`, `backup`, `admin` and `restore`.
`app` and `backup` use the same image. The image holds the code in `/app`.
`admin` is in the profile `maintenance`. `restore` is in the profile `recovery`.
A Git build context fetches the project source at an immutable commit:
`GUSTAW_RAG_WORKER_GIT_CONTEXT=https://github.com/npstash/gustaw_rag_worker.git#<commit>`.
Use BuildKit secrets or SSH forwarding for private repository access.
See [Compose build contexts](https://docs.docker.com/reference/compose-file/build/).

The PostgreSQL image has pgvector and the major version that the dump client of the image supports.
The database gets a bootstrap password through a mounted secret file on a host tmpfs.
Remove the secret declaration and its mount after the database roles exist.
The database never uses trust authentication.

The credential store of each role reads the credential daemon at `credentials.socket`.
Without a daemon, each role gets its secret variables from its own env file:
`GUSTAW_RAG_WORKER_APP_ENV_FILE`, `GUSTAW_RAG_WORKER_BACKUP_ENV_FILE`, `GUSTAW_RAG_WORKER_ADMIN_ENV_FILE`, `GUSTAW_RAG_WORKER_RECOVERY_ENV_FILE`.
Put only the variables of the role into its file. Give the file the mode 600.
After a change of a secret, restart the containers that read it.

APP_MEMORY_LIMIT (2g), DB_MEMORY_LIMIT (4g) and BACKUP_MEMORY_LIMIT (1g) limit the memory.
The roles run as APPLICATION_UID (10001) with a read-only root filesystem and no capabilities.
Docker log rotation limits the logs.
The app health check runs every APP_HEALTH_INTERVAL (30 s) with HEALTH_TIMEOUT (5 s) and APP_HEALTH_RETRIES (3 attempts).
The database health check runs every DB_HEALTH_INTERVAL (10 s) with DB_HEALTH_RETRIES (6 attempts).

The release lock records the source commits, the base image digests, the database image digest and the package versions.
It also records the MCP SDK compatibility, the Borg release series and the PostgreSQL client and server compatibility.
A release without resolved pins cannot pass the deployment validation.

| Dependency | Container | Use |
| --- | --- | --- |
| Python | Application, backup | Typed runtime |
| FastAPI and Uvicorn | Application | Internal HTTP API and TLS service |
| MCP Python SDK | Application | MCP lifecycle, tool schemas and Streamable HTTP |
| Pydantic | Application, backup | Configuration and message validation |
| SQLAlchemy, asyncpg and Alembic | Application, backup | Persistence, PostgreSQL connections and migrations |
| HTTPX and google-auth | Application | Bounded HTTP calls and Google access token refresh |
| maya-auth | Application, backup | Credential store; the wheel of its GitHub release, pinned by URL |
| Pillow and pillow-heif | Application | Photo decode, orientation and normalization |
| FFmpeg | Application | Audio normalization and upload parts |
| PostgreSQL client and Borg | Backup | Consistent dumps and encrypted archives |

The project pins the Python packages.
The decoders permit no external entities, no network resolution, no active HTML and no format outside the allowlist.
The worker applies the pixel, byte, time and memory limits before it processes untrusted content.

### 9.4 Provisioning

1. Resolve the release pins and the access to the build context.
2. Prepare the disk mounts, the marker files and the role folders.
3. Put each secret into the vault or the env files: Google OAuth client and refresh token, dependency secrets, MCP tokens.
4. Provision the TLS certificate, the private key and the trusted CA files.
5. Replace the placeholder values of the enabled functions in the configuration.
6. Run `config validate` and `storage-check`.
7. Build the application image and pull the pinned database image.
8. Start the database. Create the application and backup roles and their passwords with PostgreSQL tools.
9. Run `migrate` through the `admin` service: `docker compose -f deployment/compose.yaml run --rm admin`.
10. Run `backup-init` and export the Borg recovery key.
11. Verify each route with its fixture. Record the results and the `doctor` fingerprint in `capabilities.json`.
12. Run `worker --once` with a small source import.
13. Confirm that discovery registered each source before you give access.
14. Run `principal create` with a given token and explicit source grants.
15. Verify authenticated retrieval and the negative network checks.
16. Run a first backup and an isolated restore.
17. Run `serve` and the backup scheduler.

Make each MCP token with a minimum of MCP_TOKEN_MIN_CHARACTERS (43 characters).
Use the URL-safe text of 32 random bytes or more. Give each token its own logical secret name.
Give the same token to the MCP client through its own secret store.
To change a token, revoke the principal and register it again with the new token.

The Borg recovery key and the passphrase stay outside the backup disk.
The secrets stay in the vault or in the store of the operator, outside the primary disk.
Full recovery readiness needs the data archive and current access to the secrets.

### 9.5 Restore procedure

1. Stop the production imports and keep the MCP listener closed.
2. Select a verified archive and its release lock.
3. Provision clean isolated storage and a compatible PostgreSQL with pgvector on the `recovery` network.
4. Put the archive configuration and a target configuration into `GUSTAW_RAG_WORKER_RECOVERY_CONFIG_DIR`.
   The target configuration names a dedicated administrative database identity and the network alias.
5. Give the secrets of both configurations through the credential daemon or `GUSTAW_RAG_WORKER_RECOVERY_ENV_FILE`.
6. Run `docker compose -f deployment/compose.yaml run --rm --no-deps restore restore --isolated --archive ARCHIVE --target /restore --restore-config /run/config/target.json`.
7. Keep the `.paused` marker. Run the citation, grant and retrieval checks.
8. Check the source access again and reconcile the changes after the snapshot.
9. Keep revoked or unverifiable accounts hidden.
10. Register the MCP principals again with new tokens that the operator makes.
11. Activate the production paths only after all release checks pass.

A backup can contain documents that a source deleted after the snapshot.
Reconciliation hides them before normal agent access starts again.
An expired Gmail cursor starts a full inventory rebuild.
A changed embedding profile starts a rebuild before vector retrieval.

### 9.6 Upgrade and rollback

Back up before a schema migration.
Build a new pinned image before you change the running deployment.
Run the compatibility checks and a migration dry run on a restored copy.
Do not downgrade the database schema or the PostgreSQL major version automatically.
For an incompatible migration, roll back with the previous image and a compatible restored snapshot.
Update the processing profile hashes when the prompts, the extractors or the model identities change.

### 9.7 Observability

The logs are structured and redacted. They hold the source ID, the job ID, the stage, the duration, the retry state and the correlation ID.
They hold no document body, subject, original file name, token or complete dependency URL.
`status` and the MCP tool `source_status` show the queue depth, the source lag and the backup age.
No metrics or health port is published to the LAN.
The health check separates the process liveness from the dependency readiness.
An unavailable optional source does not cause a restart loop.

### 9.8 Tests

`./run.sh test` makes the project runtime and runs the test phases in this order:
`tests/static/`, `tests/unit/`, `tests/functional/`, `tests/qas/`.
It runs each phase also after a failure and reports each failure.
The tests write their output only into `.local_assets/` of the project.
The tests use a fake credential store of maya-auth. CI needs no secret.
The functional tests start a private PostgreSQL with pgvector from the test dependency `pgserver`.
The Borg tests use the Borg executable of the host or a project-local copy of the Ubuntu package.
[STP.md](STP.md) lists each test and the manual tests.

## 10. Architecture decisions

[ADL.md](ADL.md) records the decisions. No ADR exists.

| Choice | Reason | Alternative and tradeoff |
| --- | --- | --- |
| Integrated RAG with PostgreSQL | Atomic visibility, jobs, grants and vectors share one database | Separate vector stores add synchronization and backup work |
| Database-backed jobs | Durable retries without another server | Redis or a queue service can scale further |
| Polling with reconciliation | No inbound Google webhook or public listener | Push notifications reduce polling but add infrastructure |
| Broker summaries, direct vision | Reuse existing routes without broker image support | A future broker image contract can unify the routing |
| Local-only model policy | Keep personal data on controlled machines by default | Cloud processing can improve quality but changes the disclosure |
| Provisioned MCP tokens | Small LAN deployment without a new identity service | Full OAuth improves discovery and client compatibility |
| Borg from consistent snapshots | Encrypted recovery with deduplication | Live database folder copies can be inconsistent |
| One image with a separate backup role | Shared build with smaller backup mount authority | A single container exposes the backups to the worker |
| Credential store of maya-auth | One preload for each process; secrets from the credential daemon | Secrets only from env files remove the vault |

## 11. Open issues

These are deployment facts. While a fact is missing, the related function stays disabled.

| Missing fact | Behaviour while missing | Issue |
| --- | --- | --- |
| **MISSING:** target host memory, CPU, primary and backup disk sizes, restore benchmarks | Keep the deployment unreleased | [#1](https://github.com/npstash/gustaw_rag_worker/issues/1) |
| **MISSING:** source roots, account lists, Nextcloud folders, Google project identifiers, read-only scopes | Keep the affected accounts disabled | [#2](https://github.com/npstash/gustaw_rag_worker/issues/2) |
| **MISSING:** verified diarization backend and long recording capability | Block complete audio publication | [#3](https://github.com/npstash/gustaw_rag_worker/issues/3) |
| **MISSING:** vision and embedding model IDs, digests, dimensions, context limits | Block photo processing; disable vector publication | [#4](https://github.com/npstash/gustaw_rag_worker/issues/4) |
| **MISSING:** deployed broker and OpenCode API versions and enforced tool isolation | Disable the route | [#5](https://github.com/npstash/gustaw_rag_worker/issues/5) |
| **MISSING:** dedicated broker authorization boundary or an accepted trust boundary | Disable the route | [#6](https://github.com/npstash/gustaw_rag_worker/issues/6) |
| **MISSING:** release repository, immutable commits, image digests, certificate identity | Do not promote the image | [#7](https://github.com/npstash/gustaw_rag_worker/issues/7) |
| **MISSING:** secret places in the vault, disk UUIDs, offline recovery material | Keep the dependent roles unready | [#8](https://github.com/npstash/gustaw_rag_worker/issues/8) |
| **MISSING:** container layout of the host: each role runs as the user of `prepare.sh`, `HOME` is a tmpfs, the XDG folders of the host user are mounted below `HOME`, and `/run/gustaw` with the socket of the credential daemon is mounted read-only | The roles get their secrets only from the env files | [#9](https://github.com/npstash/gustaw_rag_worker/issues/9) |
| **MISSING:** a file mount for a `<env>_FILE` secret, e.g. the TLS private key, in the Compose file of the project | A host adds this mount with `compose.override.yaml` | [#10](https://github.com/npstash/gustaw_rag_worker/issues/10) |

## 12. Default values

| Name | Default | Unit | Configuration key | Meaning |
| --- | --- | --- | --- | --- |
| CONFIG_SCHEMA | 1 | version | schema_version | Configuration contract |
| SYSTEM_NAME | gustaw_rag_worker | name | system_name | Project identity |
| LAN_BIND_IP | 192.0.2.15 | IPv4 address | deployment.lan_ip | Documentation address of the host; Compose default of `GUSTAW_RAG_WORKER_LAN_IP` |
| LAN_ALLOWED_CIDR | — | CIDR | deployment.lan_cidr | LAN client network; deployment input |
| MCP_PORT | 8443 | TCP port | mcp.port | The only published application port |
| MCP_PROTOCOL | 2025-11-25 | protocol version | mcp.protocol | Compatibility baseline |
| MCP_CONTAINER_HOST | 0.0.0.0 | address | mcp.listen_host | Container listener; the host publish address restricts it |
| MCP_PATH | /mcp | path | mcp.path | MCP transport endpoint |
| RAG_BIND | 127.0.0.1:8081 | socket | rag.internal_bind | Container-only RAG listener |
| PRIMARY_ROOT | /srv/rag-data | host path | storage.host_primary_root | Primary mounted filesystem |
| RECORDINGS_ROOT | /srv/phone-recordings | host path | storage.host_recordings_root | Read-only source mount |
| BACKUP_ROOT | /srv/rag-backup | host path | storage.host_backup_root | Separate mounted backup filesystem |
| DATA_ROOT | /data | container path | storage.data_root | Persistent artifacts |
| MIN_FREE_BYTES | 10737418240 | bytes | storage.minimum_free_bytes | Stop new fetches below this reserve |
| DB_HOST | db | Docker DNS name | database.host | PostgreSQL service |
| DB_PORT | 5432 | TCP port | database.port | Private database socket |
| DB_NAME | gustaw_rag_worker | identifier | database.name | Database |
| DB_SCHEMA | rag | identifier | database.schema | Application schema |
| DB_APP_USER | rag_app | identifier | database.app_user | Restricted application role |
| DB_BACKUP_USER | rag_backup | identifier | database.backup_user | Snapshot and coordination role |
| MCP_TOKEN_MIN_CHARACTERS | 43 | characters | Internal | Minimum length of a given MCP bearer token |
| TOKEN_TTL | 90 | days | mcp.token_ttl_days | Maximum token lifetime |
| MCP_REQUEST_BYTES | 1048576 | bytes | mcp.request_bytes | Maximum request size |
| MCP_REQUEST_TIMEOUT | 60 | s | mcp.request_timeout_seconds | Authenticated request deadline |
| MCP_CONCURRENT_REQUESTS | 2 | requests | mcp.concurrent_requests_per_principal | Concurrent requests of each principal |
| MCP_REQUEST_RATE | 60 | requests/minute | mcp.requests_per_minute_per_principal | Rate limit of each principal |
| READ_MAX_CHARS | 16000 | characters | mcp.read_max_characters | Bounded document read |
| BACKUP_COMMAND_TIMEOUT | 3600 | s | Internal | Backup subprocess deadline |
| BACKUP_OUTPUT_MAX | 1048576 | bytes | Internal | Backup command output limit |
| BACKUP_COPY_BLOCK | 1048576 | bytes | Internal | Artifact copy block |
| CHUNK_TOKENS | 512 | tokens | rag.chunk_tokens | Target chunk size |
| CHUNK_OVERLAP | 64 | tokens | rag.chunk_overlap | Overlap of neighbour chunks |
| SEARCH_LIMIT | 10 | results | rag.search_default_limit | Default page size |
| SEARCH_MAX_LIMIT | 50 | results | rag.search_max_limit | Maximum page size |
| CANDIDATE_LIMIT | 100 | candidates/channel | rag.candidate_limit | Fusion input limit |
| RRF_K | 60 | rank constant | rag.rrf_k | Reciprocal rank fusion offset |
| POLL_INTERVAL | 300 | s | worker.poll_seconds | Source poll interval |
| RECONCILE_INTERVAL | 86400 | s | worker.reconcile_seconds | Complete inventory interval |
| FILE_STABLE_WINDOW | 60 | s | worker.file_stable_seconds | Recording stability window |
| MISSING_SCANS | 2 | scans | worker.missing_complete_scans | Complete scans without an item before its removal |
| SOURCE_ACCESS_TTL | 86400 | s | worker.source_access_ttl_seconds | Maximum age of an unverified collection access |
| WORKER_CONCURRENCY | 2 | jobs | worker.concurrency | Parallel extraction jobs |
| MODEL_CONCURRENCY | 1 | requests | worker.model_concurrency | Parallel model requests |
| JOB_ATTEMPTS | 6 | attempts | worker.attempts | Includes the first attempt |
| BACKOFF_INITIAL | 5 | s | worker.backoff_initial_seconds | First retry delay |
| BACKOFF_MAX | 900 | s | worker.backoff_max_seconds | Maximum local retry delay |
| JOB_LEASE | 120 | s | worker.lease_seconds | Claim lifetime without renewal |
| LEASE_RENEW | 30 | s | worker.lease_renew_seconds | Claim renewal interval |
| HTTP_TIMEOUT | 60 | s | worker.http_timeout_seconds | Dependency request timeout |
| MODEL_TIMEOUT | 600 | s | worker.model_timeout_seconds | Generation deadline |
| AUDIO_TIMEOUT | 14400 | s | worker.audio_timeout_seconds | Long recording request deadline |
| QUEUE_HIGH_WATER | 10000 | jobs | worker.queue_high_water | Discovery backpressure threshold |
| SOURCE_MAX_BYTES | 33554432 | bytes | worker.source_max_bytes | Maximum source object; the validation permits a maximum of 67108864 bytes |
| IMAGE_MAX_PIXELS | 40000000 | pixels | worker.image_max_pixels | Decoder memory protection |
| AUDIT_RETENTION | 30 | days | worker.audit_retention_days | Lifetime of redacted audit records |
| OBSOLETE_RETENTION | 7 | days | worker.obsolete_version_retention_days | Rollback and garbage collection delay of old versions |
| MODEL_CLOUD_ALLOWED | false | boolean | models.cloud_allowed | No cloud model disclosure |
| SUMMARY_OUTPUT_TOKENS | 512 | tokens | models.summary_output_tokens | Summary output limit |
| BROKER_URL | https://host.docker.internal:38443 | URL | models.broker.base_url | Agent Broker through the host gateway |
| OPENCODE_URL | http://host.docker.internal:4096 | URL | models.opencode.base_url | Optional direct adapter |
| OLLAMA_URL | http://host.docker.internal:11434 | URL | models.ollama.base_url | Local embeddings and optional text model |
| EMBEDDING_MODEL | embeddinggemma | model ID | models.ollama.embedding_model | Candidate; validate availability and quality |
| EMBEDDING_DIMENSIONS | 768 | dimensions | models.ollama.embedding_dimensions | Candidate profile; reject a mismatch at run time |
| AUDIO_URL | http://host.docker.internal:38445 | URL | audio.base_url | Local transcription service |
| AUDIO_PART_BYTES | 24000000 | bytes | audio.part_max_bytes | Encoded upload limit |
| AUDIO_OVERLAP | 2 | s | audio.overlap_seconds | Timestamp overlap across parts |
| ALLOW_INCOMPLETE_DIARIZATION | false | boolean | audio.allow_incomplete_diarization | Keep the complete audio requirement strict |
| CLOUD_REQUEST_CAP | 0 | requests/day | models.cloudflare.daily_request_cap, models.claude.daily_request_cap | Cloud route disabled until configured |
| BORG_REPOSITORY | /backup/borg/gustaw_rag_worker | path | backup.repository | Dedicated archive repository |
| BORG_ENCRYPTION | repokey-blake2 | Borg mode | backup.encryption | Encrypted repository |
| BACKUP_INTERVAL | 86400 | s | backup.interval_seconds | Scheduled snapshot interval |
| KEEP_DAILY | 7 | archives | backup.keep_daily | Daily retention |
| KEEP_WEEKLY | 4 | archives | backup.keep_weekly | Weekly retention |
| KEEP_MONTHLY | 6 | archives | backup.keep_monthly | Monthly retention |
| BACKUP_CHECK_INTERVAL | 7 | days | backup.check_interval_days | Archive and repository check interval |
| RESTORE_DRILL_INTERVAL | 30 | days | backup.restore_drill_days | Isolated restore drill interval |
| ARCHIVE_PREFIX | gustaw_rag_worker- | prefix | backup.archive_prefix | Retention selection |
| APP_MEMORY_LIMIT | 2g | Compose memory | compose.services.app.mem_limit | Application cap without model services |
| DB_MEMORY_LIMIT | 4g | Compose memory | compose.services.db.mem_limit | Database cap |
| BACKUP_MEMORY_LIMIT | 1g | Compose memory | compose.services.backup.mem_limit | Backup cap |
| APPLICATION_UID | 10001 | UID/GID | compose.services.app.user | Non-root application identity |
| APP_HEALTH_INTERVAL | 30 | s | compose.services.app.healthcheck.interval | Application health interval |
| HEALTH_TIMEOUT | 5 | s | compose.services.*.healthcheck.timeout | Health command timeout |
| APP_HEALTH_RETRIES | 3 | attempts | compose.services.app.healthcheck.retries | Application health failure threshold |
| DB_HEALTH_INTERVAL | 10 | s | compose.services.db.healthcheck.interval | Database health interval |
| DB_HEALTH_RETRIES | 6 | attempts | compose.services.db.healthcheck.retries | Database health failure threshold |
