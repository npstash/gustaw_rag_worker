# Product Requirements Document — gustaw_rag_worker

## 1. Goal and context

Personal information resides in separate recording, photo, mail, and document stores.
The user needs agents to find this information without manual imports.
The product provides local retrieval with evidence and original resource references.

Assumption: the target host runs Ubuntu Server and has Docker support.
Assumption: the source accounts belong to the operator, or the operator has permission to process them.

## 2. Target group

- The operator configures accounts, storage, model routes, and backups.
- LAN agents search authorized collections through MCP.
- The maintainer diagnoses failed imports through a local command interface.

## 3. Success criteria

All targets are unmeasured until implementation verification.

| Metric | Current state | Target |
| --- | --- | --- |
| Source coverage | No implementation | Every source type passes its acceptance checks |
| Evidence traceability | No implementation | Every result includes a source reference and an evidence locator |
| Isolation | No implementation | Only authenticated MCP accepts LAN connections |
| Recovery | No implementation | An isolated restore passes QAS-004 |
| Retrieval usefulness | No implementation | The evaluation corpus passes QAS-006 |
| Incremental correctness | No implementation | Replays create no duplicate visible versions |

## 4. Scope

### In scope

- Scheduled imports from configured local folders and Nextcloud photo folders.
- Direct Google APIs for individually authorized Gmail and Google Docs accounts.
- Local transcription with diarization and explicit incomplete-state handling.
- Image descriptions from a verified local vision model.
- Source summaries, chunk extraction, embeddings, and local hybrid retrieval.
- Authenticated MCP, account isolation, original links, and recording filenames.
- Secrets through the secrets proxy: from the vault of the configuration, or else from environment variables.
- A common application image and an external PostgreSQL container.
- Compose-based builds, deployment instructions, monitoring, and encrypted Borg backups.

### Out of scope

- Source edits, mail sending, public sharing, and public internet listeners.
- A web dashboard, biometric speaker identification, or automatic face identification.
- Gmail attachment imports, Sheets, Slides, arbitrary Drive files, and Nextcloud video imports.
- Automatic model downloads without an operator-selected model license and revision.
- Claims that a model summary is source evidence.
- High availability across hosts or automatic destructive recovery.
- Deployment or implementation during task 1.

## 5. Functional requirements

[SRS.md](SRS.md) defines the required behavior.

## 6. Non-functional requirements

[QAS.md](QAS.md) defines freshness, performance, isolation, recovery, resource use, and retrieval quality.

## 7. User stories

Each entry links to its issue.

| Story | Need | Requirements | Increment | Link |
| --- | --- | --- | --- | --- |
| US-01 | Import recordings with speaker turns | REQ-001–004, REQ-010–012 | I-02 | [#29](https://github.com/npstash/personal_workspace/issues/29) |
| US-02 | Find photographed information | REQ-005, REQ-013–014 | I-03 | [#30](https://github.com/npstash/personal_workspace/issues/30) |
| US-03 | Search selected mail accounts | REQ-006–007, REQ-015 | I-04 | [#31](https://github.com/npstash/personal_workspace/issues/31) |
| US-04 | Search current Google Docs | REQ-008–009, REQ-016 | I-04 | [#32](https://github.com/npstash/personal_workspace/issues/32) |
| US-05 | Retrieve reliable evidence | REQ-017–024 | I-05 | [#33](https://github.com/npstash/personal_workspace/issues/33) |
| US-06 | Protect accounts and credentials | REQ-025–031 | I-01, I-05 | [#34](https://github.com/npstash/personal_workspace/issues/34) |
| US-07 | Recover after storage failure | REQ-032–038 | I-06 | [#35](https://github.com/npstash/personal_workspace/issues/35) |
| US-08 | Operate without manual import work | REQ-039–044 | I-01, I-06 | [#36](https://github.com/npstash/personal_workspace/issues/36) |
