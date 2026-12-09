# Product Requirements Document (Living PRD)

## 1. Goal and context

- **Problem:** Recordings, photos, mail, and documents reside in separate stores. Agents need to find information across them.
- **Why now:** The operator needs agents to find new and changed content without manual imports.
- **Vision:** An authorized agent can retrieve local evidence and follow its citation to the original resource.

## 2. Target group

- **Main users:** The operator and authorized agents on the LAN.
- **Personas / segments:** The operator configures sources, model routes, storage, and backups. The maintainer diagnoses import failures locally.
- **Key needs:** Agents need access to evidence from authorized collections. The operator needs permission to process each source.
- **MISSING:** The source locations and the accounts that the operator may process. [#2](https://github.com/npstash/gustaw_rag_worker/issues/2)

## 3. Success criteria (metrics)

| Metric | Current state | Target |
| --- | --- | --- |
| Source coverage | — | The acceptance checks pass for recordings, photos, mail, and documents. |
| Evidence traceability | — | Each result includes an original reference and an evidence locator. |
| Isolation | — | Only the authenticated MCP endpoint accepts LAN connections. |
| Recovery | — | An isolated restore meets [QAS-004](QAS.md#qas-004--recoverability). |
| Retrieval usefulness | — | Search and extraction meet [QAS-006](QAS.md#qas-006--retrieval-and-extraction-usefulness) on the evaluation corpus. |
| Incremental imports | — | Repeated imports produce no duplicate visible versions. |

## 4. Scope

### In scope

- Scheduled imports from local recording folders and Nextcloud photo folders.
- Direct Google API access to each authorized Gmail and Google Docs account.
- Local transcription with speaker turns and explicit identification of incomplete transcripts.
- Photo descriptions from a verified local vision model.
- Summaries, evidence chunks, embeddings, and local hybrid search.
- Authenticated MCP access to authorized accounts, with original links and recording filenames.
- A secrets proxy that reads from the configured vault or, otherwise, from the environment.
- One application image and a separate PostgreSQL container on the target host.
- **MISSING:** Confirmation that the target host supports Ubuntu Server and Docker. [#1](https://github.com/npstash/gustaw_rag_worker/issues/1)
- Compose builds and deployment, operator instructions, monitoring, and encrypted Borg backups.

### Out of scope (non-goals)

- Changes to sources, outgoing mail, public sharing, and public internet listeners.
- A web dashboard, biometric speaker identification, and automatic face identification.
- Gmail attachments, Sheets, Slides, other Drive files, and Nextcloud videos.
- Automatic model downloads without an operator-selected model license and revision.
- Use of a generated summary as source evidence.
- High availability across hosts and automatic destructive recovery.

## 5. Functional requirements

The [SRS](SRS.md) specifies source imports, extraction, retrieval, access control, operation, and recovery.

## 6. Non-functional requirements

- **Freshness:** [QAS-001](QAS.md#qas-001--freshness).
- **Retrieval latency:** [QAS-002](QAS.md#qas-002--retrieval-latency).
- **Security:** [QAS-003](QAS.md#qas-003--security-boundary).
- **Recovery:** [QAS-004](QAS.md#qas-004--recoverability).
- **Crash consistency:** [QAS-005](QAS.md#qas-005--crash-consistency-and-bounded-recovery).
- **Retrieval and extraction quality:** [QAS-006](QAS.md#qas-006--retrieval-and-extraction-usefulness).
- **Resource control and availability:** [QAS-007](QAS.md#qas-007--resource-and-dependency-isolation).
- **Backup failure reporting:** [QAS-008](QAS.md#qas-008--backup-failure-visibility).

## 7. User stories (living layer — GitHub Issues)

| # | Story | Requirements | Link |
| --- | --- | --- | --- |
| US-01 | As an operator, I need to import recordings with speaker turns. | REQ-001–004, REQ-010–012 | [#11](https://github.com/npstash/gustaw_rag_worker/issues/11) |
| US-02 | As an agent, I need to find information in photos. | REQ-005, REQ-013–014 | [#12](https://github.com/npstash/gustaw_rag_worker/issues/12) |
| US-03 | As an agent, I need to search selected mail accounts. | REQ-006–007, REQ-015 | [#13](https://github.com/npstash/gustaw_rag_worker/issues/13) |
| US-04 | As an agent, I need to search current Google Docs. | REQ-008–009, REQ-016 | [#14](https://github.com/npstash/gustaw_rag_worker/issues/14) |
| US-05 | As an agent, I need reliable evidence and references to its source. | REQ-017–024 | [#15](https://github.com/npstash/gustaw_rag_worker/issues/15) |
| US-06 | As an operator, I need to protect accounts and credentials. | REQ-025–031 | [#16](https://github.com/npstash/gustaw_rag_worker/issues/16) |
| US-07 | As an operator, I need to recover data after a storage failure. | REQ-032–038 | [#17](https://github.com/npstash/gustaw_rag_worker/issues/17) |
| US-08 | As an operator, I need imports to run without manual intervention. | REQ-039–044 | [#18](https://github.com/npstash/gustaw_rag_worker/issues/18) |
