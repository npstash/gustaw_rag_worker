# Software Requirements Specification (SRS)

**Requirement format:** EARS

The [functional tests](STP.md#3-functional-tests) cover the requirements and both interfaces.

## 1. Source discovery

#### REQ-001 — Local recordings

The worker shall discover supported recordings below each configured source root.

[F-01](STP.md#f-01)

#### REQ-002 — Stable input

When a recording becomes stable, the worker shall create a durable import job.

[F-02](STP.md#f-02)

#### REQ-003 — Safe paths

The worker shall reject source paths that resolve outside an authorized root.

[F-03](STP.md#f-03)

#### REQ-004 — Reconciliation

When a source scan completes, the worker shall reconcile additions, changes, moves, and confirmed removals.

[F-04](STP.md#f-04)

#### REQ-005 — Nextcloud photos

The worker shall discover and download configured photos through the Nextcloud WebDAV API.

[F-05](STP.md#f-05)

#### REQ-006 — Gmail accounts

The worker shall read mail through the Gmail API for each authorized account in the configuration.

[F-06](STP.md#f-06)

#### REQ-007 — Gmail history

If Gmail rejects a history cursor, then the worker shall rebuild that account's inventory without duplicate visible documents.

[F-07](STP.md#f-07)

#### REQ-008 — Google Docs

The worker shall discover Google Docs through Drive and read their content through the Docs API.

[F-08](STP.md#f-08)

#### REQ-009 — Google account isolation

The worker shall keep credentials, cursors, quotas, and failures separate for each Google account.

[F-09](STP.md#f-09)

## 2. Extraction and generation

#### REQ-010 — Transcription

The worker shall upload recordings to the configured local OpenAI-compatible transcription service.

[F-10](STP.md#f-10)

#### REQ-011 — Diarization

The worker shall request speaker turns with timestamps for each recording.

[F-11](STP.md#f-11)

#### REQ-012 — Missing diarization

If diarization is unavailable, then the worker shall mark the transcript incomplete and schedule capability recovery.

[F-12](STP.md#f-12)

#### REQ-013 — Vision

The worker shall describe each supported photo through a verified vision-capable model route.

[F-13](STP.md#f-13)

#### REQ-014 — Image evidence

The worker shall distinguish observed text, visual descriptions, and uncertain inferences in each photo description.

[F-14](STP.md#f-14)

#### REQ-015 — Mail normalization

The worker shall preserve message headers, body evidence, source identifiers, and account identity.

[F-15](STP.md#f-15)

#### REQ-016 — Document completeness

The worker shall extract Google Docs tabs, nested tabs, tables, headings, headers, footers, and footnotes.

[F-16](STP.md#f-16)

#### REQ-017 — Summaries

The worker shall create a bounded summary that references extracted evidence for each document version.

[F-17](STP.md#f-17)

#### REQ-018 — Generation validation

If model output fails validation, then the worker shall reject that output and retain the recoverable job state.

[F-18](STP.md#f-18)

#### REQ-019 — Model policy

The worker shall use only model routes that the document's data policy permits.

[F-19](STP.md#f-19)

## 3. Retrieval and lifecycle

#### REQ-020 — Local RAG

The worker shall send normalized evidence, summaries, and embeddings to the local RAG backend.

[F-20](STP.md#f-20)

#### REQ-021 — Citations

The MCP service shall return the original reference and evidence locator for each search result.

[F-21](STP.md#f-21)

#### REQ-022 — Version publication

The RAG backend shall publish each document version atomically after its required stages succeed.

[F-22](STP.md#f-22)

#### REQ-023 — Deletion and revocation

When the worker confirms removal or access loss, the RAG backend shall hide the affected document from retrieval.

[F-23](STP.md#f-23)

#### REQ-024 — Reprocessing

When a processing profile changes, the worker shall rebuild affected versions without mixing embedding profiles.

[F-24](STP.md#f-24)

## 4. Security and interfaces

#### REQ-025 — MCP transport

The application shall provide an HTTP MCP endpoint with authentication on the configured LAN address.

[F-25](STP.md#f-25)

#### REQ-026 — Network boundary

The deployment shall expose no project listener to the LAN except the authenticated MCP endpoint.

[F-26](STP.md#f-26)

#### REQ-027 — Authorization

The MCP service shall enforce principal permissions before reading document content or metadata.

[F-27](STP.md#f-27)

#### REQ-028 — Credential providers

The application shall limit secret operations to reads through the secrets proxy.

- Given a configured vault, when the application requests a secret, then the proxy reads from that vault.
- Given VAULT (empty text), when the application requests a secret, then the proxy reads from the environment.
- Given a secret, when the application uses it, then it never writes, creates, generates, rotates, or stores it.

[F-28](STP.md#f-28)

#### REQ-029 — Secret handling

The application shall exclude credentials from model prompts, logs, images, source control, and retrieval results.

[F-29](STP.md#f-29)

#### REQ-030 — Untrusted content

The application shall process source content as data without executing embedded instructions or external resource requests.

[F-30](STP.md#f-30)

#### REQ-031 — Source authority

The worker shall perform only read operations on source systems.

[F-31](STP.md#f-31)

## 5. Deployment, persistence, and recovery

#### REQ-032 — Common image

The deployment shall use one application image for the worker, RAG, MCP, and backup roles.

[F-32](STP.md#f-32)

#### REQ-033 — Compose deployment

The deployment shall build application repositories and pull dependency images through one Compose file.

[F-33](STP.md#f-33)

#### REQ-034 — Configurable storage

The application shall use configurable storage paths and verify the expected mounted disks before writes.

[F-34](STP.md#f-34)

#### REQ-035 — Backup scope

The backup role shall archive every persistent project dataset that restoration requires.

[F-35](STP.md#f-35)

#### REQ-036 — Backup consistency

The backup role shall create a recoverable database snapshot with its referenced immutable artifacts.

[F-36](STP.md#f-36)

#### REQ-037 — Restore

The deployment shall support an isolated restore with integrity checks before production activation.

[F-37](STP.md#f-37)

#### REQ-038 — Backup failure

If a backup fails, then the application shall report the stale recovery point and keep the last successful archive.

[F-38](STP.md#f-38)

## 6. Operation

#### REQ-039 — Replay safety

When a job repeats, the worker shall prevent duplicate published chunks and document versions.

[F-39](STP.md#f-39)

#### REQ-040 — Durable scheduling

The worker shall persist import events before advancing their source cursor.

[F-40](STP.md#f-40)

#### REQ-041 — Fault isolation

If a dependency fails, then the worker shall delay dependent jobs without stopping unrelated source imports.

[F-41](STP.md#f-41)

#### REQ-042 — Bounded work

The worker shall enforce configured concurrency, size, retry, timeout, and storage limits.

[F-42](STP.md#f-42)

#### REQ-043 — Operator control

The application shall provide local status, retry, pause, reindex, backup, and diagnostic commands.

[F-43](STP.md#f-43)

#### REQ-044 — Dummy configuration

The application shall reject required dummy values before it enables the production functions that use them.

[F-44](STP.md#f-44)

## User interface

### UI-01 — Agent retrieval

- **Purpose:** Find evidence in authorized collections.
- **Shows:** Excerpts, source references, timestamps, processing warnings, and retrieval mode.
- **Actions:** When an agent searches, the MCP service shall return authorized evidence with citations (REQ-020–023, REQ-027).
  When an agent reads evidence, the MCP service shall return a bounded excerpt (REQ-021, REQ-027).
  When an agent requests source status, the MCP service shall show authorized source freshness (REQ-027).
- **Feedback:** Structured errors distinguish invalid input, denial, and dependency failure.
- **Realization:** MCP tools in the [container interfaces](DESIGN.md#61-container-interfaces).

[F-45](STP.md#f-45)

### UI-02 — Local operation

- **Purpose:** Maintain imports and recovery without another network listener.
- **Shows:** Job counts, failed stages, disk identity, account status, and backup age.
- **Actions:** When an operator requests status or diagnostics, the application shall report local state (REQ-043).
  When the operator requests retry, pause, reindexing, or backup, the application shall run the local operation (REQ-043).
- **Feedback:** The operator receives an exit status and redacted structured output.
- **Realization:** A local command interface through Docker Compose.

[F-46](STP.md#f-46)

## Default values

| Name | Default | Unit | Configuration key | Meaning |
| --- | --- | --- | --- | --- |
| VAULT | Empty text | — | credentials.vault | A configured name selects the vault. Empty text selects the environment. |
