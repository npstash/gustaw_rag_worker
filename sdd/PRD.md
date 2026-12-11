# Product Requirements Document — gustaw_rag_worker

## 1. Goal and context

Personal information resides in separate recording, photo, mail, and document stores.
The user needs agents to find this information without manual imports.
The product provides local retrieval with evidence and original resource references.

Assumption: the target host runs Ubuntu Server and has Docker support.
Assumption: the source accounts belong to the operator, or the operator has permission to process them.

## 2. Target group

- **Main users:** the operator, who configures accounts, storage, model routes, and backups.
- **Personas / segments:** LAN agents, which search authorized collections through MCP; the maintainer, who diagnoses failed imports through the local commands.
- **Key needs:** find personal evidence without manual imports, with references to the original resources.

## 3. Success criteria (metrics)

| Metric | Current state | Target |
| :-: | :-: | :-: |
| Source coverage | Not measured | Every source type passes its manual tests in STP |
| Evidence traceability | Not measured | Every result includes a source reference and an evidence locator |
| Isolation | Not measured | Only authenticated MCP accepts LAN connections |
| Recovery | Not measured | An isolated restore passes QAS-004 |
| Retrieval usefulness | Not measured | The evaluation corpus passes QAS-006 |
| Incremental correctness | Not measured | Replays create no duplicate visible versions |

## 4. Scope

### In scope

- Scheduled imports from configured local folders and Nextcloud photo folders.
- Direct Google APIs for individually authorized Gmail and Google Docs accounts.
- Local transcription with diarization and explicit incomplete-state handling.
- Image descriptions from a verified local vision model.
- Source summaries, chunk extraction, embeddings, and local hybrid retrieval.
- Authenticated MCP, account isolation, original links, and recording filenames.
- Secrets through the credential store of maya-auth.
- A common application image and an external PostgreSQL container.
- Compose-based builds, deployment instructions, monitoring, and encrypted Borg backups.

### Out of scope (non-goals)

- Source edits, mail sending, public sharing, and public internet listeners.
- A web dashboard, biometric speaker identification, or automatic face identification.
- Gmail attachment imports, Sheets, Slides, arbitrary Drive files, and Nextcloud video imports.
- Automatic model downloads without an operator-selected model license and revision.
- Claims that a model summary is source evidence.
- High availability across hosts or automatic destructive recovery.

## 5. Functional requirements

[SRS.md](SRS.md) defines the required behavior.

## 6. Non-functional requirements

- **Performance:** QAS-002
- **Security:** QAS-003
- **Scalability:** QAS-007
- **Availability:** QAS-001, QAS-004, QAS-005, QAS-008
- **Retrieval quality:** QAS-006

## 7. User stories (living layer — GitHub Issues)

| # | Story | Requirements | Link |
| :-: | :-: | :-: | :-: |
| US-01 | Import recordings with speaker turns | REQ-001–004, REQ-010–012 | [#11](https://github.com/npstash/gustaw_rag_worker/issues/11) |
| US-02 | Find photographed information | REQ-005, REQ-013–014 | [#12](https://github.com/npstash/gustaw_rag_worker/issues/12) |
| US-03 | Search selected mail accounts | REQ-006–007, REQ-015 | [#13](https://github.com/npstash/gustaw_rag_worker/issues/13) |
| US-04 | Search current Google Docs | REQ-008–009, REQ-016 | [#14](https://github.com/npstash/gustaw_rag_worker/issues/14) |
| US-05 | Retrieve reliable evidence | REQ-017–024 | [#15](https://github.com/npstash/gustaw_rag_worker/issues/15) |
| US-06 | Protect accounts and credentials | REQ-025–031 | [#16](https://github.com/npstash/gustaw_rag_worker/issues/16) |
| US-07 | Recover after storage failure | REQ-032–038 | [#17](https://github.com/npstash/gustaw_rag_worker/issues/17) |
| US-08 | Operate without manual import work | REQ-039–044 | [#18](https://github.com/npstash/gustaw_rag_worker/issues/18) |
