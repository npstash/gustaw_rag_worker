# Sources and evidence — gustaw_rag_worker

Research date: 2026-11-16.
External documentation supports protocol facts, not the availability of the operator's deployed services.
Pinned versions and live contract probes remain release requirements.

## Primary documentation

| Source | Design use |
| --- | --- |
| [Docker Compose build specification](https://docs.docker.com/reference/compose-file/build/) | Git build contexts, additional contexts, and build secrets |
| [MCP Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) | HTTP transport, protocol negotiation, and Origin checks |
| [MCP authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization) | Distinction between provisioned bearer tokens and the standard OAuth profile |
| [Gmail synchronization](https://developers.google.com/workspace/gmail/api/guides/sync) | Initial synchronization, history cursors, and full resynchronization |
| [Drive changes](https://developers.google.com/workspace/drive/api/guides/manage-changes) | Change tokens and incremental account inventories |
| [Google Docs tabs](https://developers.google.com/workspace/docs/api/how-tos/tabs) | Extraction across all document tabs and child tabs |
| [Google native-app OAuth](https://developers.google.com/identity/protocols/oauth2/native-app) | Loopback consent and PKCE for the operator's token procedure |
| [Google OAuth](https://developers.google.com/identity/protocols/oauth2/web-server) | Offline access, refresh tokens, and authorization lifecycle |
| [Nextcloud WebDAV](https://docs.nextcloud.com/server/latest/developer_manual/client_apis/WebDAV/basic.html) | Supported API access to file content and metadata |
| [OpenCode server](https://opencode.ai/docs/server/) | Server-specific API contract; not an OpenAI chat endpoint |
| [Ollama embeddings](https://docs.ollama.com/api/embed) | Embedding requests, dimensions, and explicit truncation control |
| [pgvector](https://github.com/pgvector/pgvector) | Exact and approximate vector retrieval within PostgreSQL |
| [Borg create](https://borgbackup.readthedocs.io/en/stable/usage/create.html) | Archive creation and encryption-related operational behavior |
| [Borg prune](https://borgbackup.readthedocs.io/en/stable/usage/prune.html) | Retention selection and subsequent compaction |

The inspected OpenCode URL redirected to versioned documentation.
Do not infer the deployed OpenCode API from an unversioned URL.
The selected MCP protocol is a deliberate baseline, not a claim about the latest specification.

## Workspace evidence

| Source | Verified observation |
| --- | --- |
| [Agent Broker README](../../gustaw_agent_broker/README.md) | Deployment verification excludes a working agent behind the broker |
| [Agent Broker DESIGN](../../gustaw_agent_broker/sdd/DESIGN.md) | Custom session API, Basic authentication, SSE, and limited command deduplication |
| [Audio DESIGN](../../gustaw_audio_service/sdd/DESIGN.md) | OpenAI-compatible transcription with diarization extensions and volatile async jobs |
| [Vault README](../../../../maya/tools/auth/README.md) | `credstore` contract, secrets proxy, clone keys, enrollment, and access-log writes |
| [SDD workflow](../../../../maya/tools/sdd-templates/workflow.md) | Full SDD structure and verification phases |

The audio document explicitly excludes a real speaker provider from its current scope.
Therefore gustaw_rag_worker cannot claim a working diarization dependency from that design alone.
No deployment service, source account, or secret store was contacted during task 1.

## Applied repository rules

- `repo-structure`: place the project in the existing Gustaw category.
- `sdd-documentation`: use the full SDD workflow and named default values.
- `architecture-decision-log`: keep architectural choices in `sdd/ADL.md`.
- `decision-gates`: automatic-choice authorization replaces design confirmation gates for this task.
- `credentials-from-vault`: the worker reads secrets only through its copy of the secrets proxy.
- `vault-system-names`: unprovisioned mappings remain placeholders; do not invent real vault system names.
- `deliverables-only`: keep only reviewable documents and configuration examples.
- `nothing-outside-repo`: write every task artifact inside the repository.
- `repo-structure-template`: ask whether the existing structure skill needs an update.

The structure-skill question was submitted without blocking the authorized documentation work.
The project uses the existing layout, so no skill change is needed by default.
