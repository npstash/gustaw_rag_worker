# Software Requirements Specification — gustaw_rag_worker

**Requirement format:** EARS.

Automatic-choice authorization selects EARS for this project.
Each requirement has an acceptance check in [VERIFICATION.md](VERIFICATION.md).

## 1. Source discovery

### REQ-001 — Local recordings
The worker shall discover supported recordings below each configured source root.

### REQ-002 — Stable input
When a recording becomes stable, the worker shall create a durable import job.

### REQ-003 — Safe paths
The worker shall reject source paths that resolve outside an authorized root.

### REQ-004 — Reconciliation
When a source scan completes, the worker shall reconcile additions, changes, moves, and confirmed removals.

### REQ-005 — Nextcloud photos
The worker shall discover and download configured photos through the Nextcloud WebDAV API.

### REQ-006 — Gmail accounts
The worker shall read mail through the Gmail API for each configured authorized account.

### REQ-007 — Gmail history
If Gmail rejects a history cursor, then the worker shall rebuild that account's inventory without duplicate visible documents.

### REQ-008 — Google Docs
The worker shall discover Google Docs through Drive and read their content through the Docs API.

### REQ-009 — Google account isolation
The worker shall keep credentials, cursors, quotas, and failures separate for each Google account.

## 2. Extraction and generation

### REQ-010 — Transcription
The worker shall upload recordings to the configured local OpenAI-compatible transcription service.

### REQ-011 — Diarization
The worker shall request speaker turns with timestamps for each recording.

### REQ-012 — Missing diarization
If diarization is unavailable, then the worker shall mark the transcript incomplete and schedule capability recovery.

### REQ-013 — Vision
The worker shall describe each supported photo through a verified vision-capable model route.

### REQ-014 — Image evidence
The worker shall distinguish observed text, visual descriptions, and uncertain inferences in photo output.

### REQ-015 — Mail normalization
The worker shall preserve mail headers, body evidence, source identifiers, and account identity.

### REQ-016 — Document completeness
The worker shall extract Google Docs tabs, nested tabs, tables, headings, headers, footers, and footnotes.

### REQ-017 — Summaries
The worker shall create a bounded summary that references extracted evidence for each document version.

### REQ-018 — Generation validation
If model output fails validation, then the worker shall reject that output and retain the recoverable job state.

### REQ-019 — Model policy
The worker shall use only model routes allowed by the document's data policy.

## 3. Retrieval and lifecycle

### REQ-020 — Local RAG
The worker shall feed normalized evidence, summaries, and embeddings into the local RAG backend.

### REQ-021 — Citations
The MCP service shall return the original reference and evidence locator for each search result.

### REQ-022 — Version publication
The RAG backend shall publish each document version atomically after its required stages succeed.

### REQ-023 — Deletion and revocation
When removal or access loss is confirmed, the RAG backend shall hide the affected document from retrieval.

### REQ-024 — Reprocessing
When a processing profile changes, the worker shall rebuild affected versions without mixing embedding profiles.

## 4. Security and interfaces

### REQ-025 — MCP transport
The application shall provide an HTTP MCP endpoint with authentication on the configured LAN address.

### REQ-026 — Network boundary
The deployment shall expose no project listener to the LAN except the authenticated MCP endpoint.

### REQ-027 — Authorization
The MCP service shall enforce principal permissions before reading document content or metadata.

### REQ-028 — Credential providers
The application shall read each secret through the secrets proxy: from the configured vault, or else from environment variables.
The application shall not write, create, generate, rotate, or store a secret.

### REQ-029 — Secret handling
The application shall exclude credentials from model prompts, logs, images, source control, and retrieval results.

### REQ-030 — Untrusted content
The application shall process source content as data without executing embedded instructions or external resource requests.

### REQ-031 — Source authority
The worker shall perform only read operations on source systems.

## 5. Deployment, persistence, and recovery

### REQ-032 — Common image
The deployment shall use one application image for the worker, RAG, MCP, and backup roles.

### REQ-033 — Compose deployment
The deployment shall build application repositories and pull dependency images through one Compose file.

### REQ-034 — Configurable storage
The application shall use configurable storage paths and verify the expected mounted disks before writes.

### REQ-035 — Backup scope
The backup role shall archive every persistent project dataset needed for restoration.

### REQ-036 — Backup consistency
The backup role shall create a recoverable database snapshot with its referenced immutable artifacts.

### REQ-037 — Restore
The deployment shall support an isolated restore with integrity checks before production activation.

### REQ-038 — Backup failure
If a backup fails, then the application shall report its stale recovery point and preserve the last successful archive.

## 6. Operation

### REQ-039 — Replay safety
When a job repeats, the worker shall prevent duplicate published chunks and document versions.

### REQ-040 — Durable scheduling
The worker shall persist import events before advancing their source cursor.

### REQ-041 — Fault isolation
If a dependency fails, then the worker shall delay dependent jobs without stopping unrelated source imports.

### REQ-042 — Bounded work
The worker shall enforce configured concurrency, size, retry, timeout, and storage limits.

### REQ-043 — Operator control
The application shall provide local status, retry, pause, reindex, backup, and diagnostic commands.

### REQ-044 — Dummy configuration
The application shall reject unresolved required dummy values before enabling their dependent production functions.

## User interface

### UI-01 — Agent retrieval

- **Purpose:** Find evidence in authorized collections.
- **Shows:** Excerpts, source references, timestamps, processing warnings, and retrieval mode.
- **Actions:** Search, read bounded evidence, and inspect authorized source freshness.
- **Feedback:** Structured errors distinguish invalid input, denial, and dependency failure.
- **Realization:** MCP tools; see DESIGN section 6.

### UI-02 — Local operation

- **Purpose:** Maintain imports and recovery without another network listener.
- **Shows:** Job counts, failed stages, disk identity, account status, and backup age.
- **Actions:** Execute the local commands in OPERATIONS.
- **Feedback:** Exit status and redacted structured output.
- **Realization:** CLI through Docker Compose.

## Default values

This document introduces no numeric defaults.
[CONFIGURATION.md](CONFIGURATION.md) owns runtime defaults.
[QAS.md](QAS.md) owns evaluation targets.
