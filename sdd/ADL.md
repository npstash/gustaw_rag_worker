# Architecture Decision Log — gustaw_rag_worker

The user authorized automatic design choices for task 1.
Entries attributed to GPT-6 record actions taken under that authorization.
The commit field records the repository HEAD when the actions were applied.

- 20261116-01 Nestor c68ba2c8843d Import recordings, Nextcloud photos, Gmail messages, and Google Docs into local RAG.
- 20261116-02 Nestor c68ba2c8843d Expose authenticated HTTP MCP as the only project listener on the LAN.
- 20261116-03 Nestor c68ba2c8843d Provide config and vault credential-provider realizations.
- 20261116-04 Nestor c68ba2c8843d Use a common application image with separate containers allowed for external dependencies.
- 20261116-05 GPT-6 c68ba2c8843d Embed the local RAG service and store durable state and vectors in PostgreSQL with pgvector.
- 20261116-06 GPT-6 c68ba2c8843d Use database-backed jobs with leases, fencing tokens, and idempotent publication.
- 20261116-07 GPT-6 c68ba2c8843d Poll source APIs and reconcile complete inventories without public webhook listeners.
- 20261116-08 GPT-6 c68ba2c8843d Persist source events before advancing their cursors.
- 20261116-09 GPT-6 c68ba2c8843d Keep source identities and authorization separate from content deduplication.
- 20261116-10 GPT-6 c68ba2c8843d Store immutable original captures and derived evidence with versioned source locators.
- 20261116-11 GPT-6 c68ba2c8843d Block complete audio publication when diarization is unavailable.
- 20261116-12 GPT-6 c68ba2c8843d Keep speaker labels recording-scoped without automatic personal identity inference.
- 20261116-13 GPT-6 c68ba2c8843d Use a restricted Agent Broker route for summaries and a verified local route for vision.
- 20261116-14 GPT-6 c68ba2c8843d Keep cloud model routes disabled unless the configured data policy permits them.
- 20261116-15 GPT-6 c68ba2c8843d Disable agent tools and reject routes that cannot enforce content-only processing.
- 20261116-16 GPT-6 c68ba2c8843d Combine authorized lexical and vector retrieval while preserving original evidence citations.
- 20261116-17 GPT-6 c68ba2c8843d Publish document versions and embedding-profile changes atomically.
- 20261116-18 GPT-6 c68ba2c8843d Hide confirmed removed or unauthorized content and reject stale publication attempts.
- 20261116-19 GPT-6 c68ba2c8843d Authenticate LAN MCP clients with provisioned bearer tokens over TLS and explicit source grants.
- 20261116-20 GPT-6 c68ba2c8843d Keep administration local and prohibit source mutations through retrieval tools.
- 20261116-21 GPT-6 c68ba2c8843d Use per-account Google OAuth and read-only Google API scopes.
- 20261116-22 GPT-6 c68ba2c8843d Implement the vault provider through credstore without provider fallback.
- 20261116-23 GPT-6 c68ba2c8843d Run the backup role from the common image with separate credentials and backup-disk authority.
- 20261116-24 GPT-6 c68ba2c8843d Back up consistent database snapshots and pinned immutable artifacts with encrypted Borg archives.
- 20261116-25 GPT-6 c68ba2c8843d Maintain independent credential recovery coverage for restored data.
- 20261116-26 GPT-6 c68ba2c8843d Validate physical storage identity before writes and suppress deletion inference after incomplete scans.
- 20261116-27 GPT-6 c68ba2c8843d Revalidate source permissions and rotate restored MCP tokens before production recovery activation.
