# Verification — gustaw_rag_worker

Status: acceptance specification. Local automated tests are listed in [STP.md](STP.md).
Release acceptance requires recorded results for the applicable procedures and gates.

## Phases

| Phase | Folder | Checks |
| --- | --- | --- |
| Static | `tests/static/` | Strict typing, lint, schemas, secret detection, dependency pins, Compose validation |
| Unit | `tests/unit/` | Identity, cursor transactions, MIME extraction, chunk locators, policy, retries, and redaction |
| Functional | `tests/functional/` | Source contracts, durable state, authenticated MCP, and backup lifecycle |
| Quality | `tests/qas/` | QAS scenarios with recorded workload and hardware |

Run all phases in order, including later phases after earlier failures.
Save generated reports, fake source files, databases, and logs beneath `.local_assets/`.
The `run.sh test` command uses a project-local runtime.
CI follows repository rule `tests-and-ci`; private credentials are never CI prerequisites.
Dependency owners must provide verified fakes or contract-derived mocks.
A missing required test dependency fails explicitly instead of silently skipping coverage.

## Acceptance checks

### AT-01 — Recording import

Use stable, growing, renamed, corrupt, oversize, duplicate, and symlinked recording fixtures.
Include overlapping speech, silence, code-switching, and a recording that requires upload splitting.
Verify timestamps, part-scoped speakers, original paths, stable identities, and unchanged source files.
Make the transcription service return missing diarization and confirm blocked publication.
Restart an async audio service and verify safe requeue from its missing job.

### AT-02 — Photo import

Exercise a nested WebDAV folder, ETag change, rename, removal, and denied access.
Include JPEG, PNG, HEIC, corrupt bytes, oversized pixel dimensions, and misleading file extensions.
Verify original IDs and paths survive rename.
Require a vision fixture that fails under a text-only route.
Check uncertainty fields and the separation of visible text from inferred descriptions.

### AT-03 — Gmail synchronization

Use separate accounts with overlapping subjects and message IDs in their test namespaces.
Exercise MIME nesting, HTML-only bodies, labels, trash moves, and deleted messages.
Create mail during initial inventory and confirm that history replay imports it.
Expire the history marker and confirm complete reconciliation without duplicate visible versions.
Inject pagination failure and confirm no deletion sweep or cursor advancement past uncommitted events.
Verify attachment metadata without attachment imports or remote-content requests.

### AT-04 — Google Docs synchronization

Exercise nested tabs, tables, headings, footnotes, duplicate titles, renames, and revision races.
Include explicit shared-drive configuration and a removed permission.
Modify a document during inventory; verify the captured start token closes the discovery gap.
Confirm source links and tab locators.
Verify embedded-image omissions are reported rather than silently treated as extracted text.

### AT-05 — Durability and lifecycle

Terminate the worker before and after every event transaction, artifact rename, and publication transaction.
Repeat pages and jobs; delay a worker until its lease expires.
Confirm fencing rejects the old worker's publication.
Delete a source while extraction runs and confirm deletion wins.
Change processing and embedding profiles, then verify atomic activation and safe rollback.
Lose a source mount and verify that absence creates no deletion events.

### AT-06 — Evidence and retrieval

Run the QAS corpus through lexical, vector, and fused retrieval.
Validate every result against its immutable version and evidence locator.
Check original paths, native IDs, mail account context, and Docs tab links.
Measure summary claim support separately from retrieval relevance.
Disable embeddings and verify explicit lexical fallback.
Reject mismatched embedding dimensions and invalid signed cursors.
Measure all stated QAS latency and relevance targets.

### AT-07 — MCP and authorization

Test absent, malformed, expired, revoked, and valid tokens.
Check per-account and per-source grants across search, read, source references, and status.
Attempt direct document IDs, filter overrides, page-cursor reuse, and cross-principal cursor reuse.
Verify that forbidden IDs and absent IDs have equivalent public results.
Test invalid Host, supplied Origin, request size, and rate limits.
Confirm the supported client handles TLS, configured bearer headers, and MCP initialization.

### AT-08 — Credential and model containment

Read the secrets of a role through the secrets proxy from the environment and from a vault.
Use the repository's verified `credstore_fake` for vault unit tests.
Test missing secrets and placeholder vault entries without fallback to the other provider.
Confirm that no command writes, creates, or stores a secret.
Inspect logs, images, exceptions, model prompts, and result messages for secret canaries.
Place tool instructions and external URLs inside every source format.
Confirm that no model route executes tools or fetches embedded remote resources.
Verify local-only behavior during local outages and exhaustion of optional cloud quotas.

### AT-09 — Limits and networking

Apply the resource caps and saturate each queue independently.
Verify the healthy-source freshness target while another dependency stalls.
Run a port scan from a different LAN machine and inspect host publish rules.
Confirm PostgreSQL and internal RAG are unreachable from the LAN.
Test bridge access to host-native audio without broadening its LAN exposure.
Verify wrong disk identities, read-only sources, and low-space behavior.

### AT-10 — Backup and restore

Back up while source scans, model calls, and version publication are active.
Verify the exported database snapshot and artifact pins remain coherent.
Interrupt Borg and confirm earlier archives remain usable and pruning does not run.
Test retention against a separate dummy archive prefix.
Restore on clean storage without access to the original data disk.
Verify credentials recovery coverage, active artifacts, revoked tokens, and source reconciliation before activation.
Measure backup age and restore duration against QAS-004.

### AT-11 — Deployment and operations

Validate JSON and Compose with dummy substitutions in an isolated setup.
Build from immutable Git contexts and verify the common image across app and backup.
Check that no source checkout or secret enters image layers accidentally.
Validate schema migrations against the previous release's restored database.
Test status, pause, resume, retry, reindex, backup, and isolated restore commands.
Confirm every enabled dummy dependency prevents production readiness.

## Traceability matrix

| Requirements | Design area | Acceptance checks |
| --- | --- | --- |
| REQ-001–004 | Source connectors and discovery | AT-01, AT-05 |
| REQ-005 | Nextcloud connector | AT-02 |
| REQ-006–007 | Gmail connector and history | AT-03 |
| REQ-008–009 | Google adapters and account state | AT-03, AT-04, AT-07 |
| REQ-010–012 | Audio adapter and capability state | AT-01 |
| REQ-013–014 | Vision adapter and output schema | AT-02 |
| REQ-015 | MIME normalization | AT-03 |
| REQ-016 | Docs extraction | AT-04 |
| REQ-017–018 | Summary contract and evidence validation | AT-06, AT-08 |
| REQ-019 | Model policy | AT-08, AT-09 |
| REQ-020–021 | Internal RAG and citations | AT-06 |
| REQ-022–024 | Publication and lifecycle | AT-05, AT-06 |
| REQ-025–027 | Gateway and authorization | AT-07, AT-09 |
| REQ-028–030 | Credential interface and containment | AT-08 |
| REQ-031 | Source authority | AT-01, AT-02, AT-03, AT-04 |
| REQ-032–033 | Common image and Compose | AT-11 |
| REQ-034 | Mount validation | AT-09 |
| REQ-035–038 | Backup and restore | AT-10 |
| REQ-039–040 | Durable event and job state | AT-05 |
| REQ-041–042 | Scheduler and limits | AT-09 |
| REQ-043–044 | Local operations and validation | AT-11 |

## Documentation review for task 1

Check local links, JSON syntax, requirement coverage, decision-log format, and named default references.
Parse the Compose blueprint when a local YAML parser is available.
These checks validate the documentation artifacts only.
They do not establish service compatibility, build success, network isolation, or recovery performance.

### Task 1 review result

Review date: 2026-11-16.

- JSON syntax passed for both example configuration files.
- YAML syntax passed for the Compose blueprint.
- Local document links resolved.
- Every SRS requirement has a traceability-matrix entry.
- Decision-log entry format and named-default uniqueness passed.
- The blueprint declares a common application image for app and backup.
- Only the app service declares a published port in the blueprint.
- Whitespace and prose sentence-length checks passed.

Docker Compose execution, image builds, live integration, and application acceptance tests were not run.
The port review checks declarations only; it does not prove deployed network isolation.
