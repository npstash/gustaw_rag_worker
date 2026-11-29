# Configuration — gustaw_rag_worker

## Configuration contract

The [example configuration](../../../../local/configs/gustaw_rag_worker/config.example.json) contains dependency addresses and runtime defaults.
It also names the place of each secret. It contains no secret value.
It is a review template, not a valid production input.

Copy private deployment configuration into the project's ignored `.local_assets/deployment/` folder.
The deployed application reads a read-only mount at `/run/config/config.json`.
Use JSON Schema validation with unknown fields rejected.
Require explicit source IDs, account IDs, and provider selections.
Reject duplicate identities and unsafe paths before starting source work.

The `example_only` flag prevents application startup.
The production validator also rejects dummy markers in enabled dependency fields.
Disabled optional dependencies may retain dummy fields.
Validate the configuration before fetching secrets or contacting sources.
An unavailable source does not prevent authorized retrieval from healthy collections.

No secret belongs in Compose interpolation, build arguments, image layers, or command arguments.
Environment variables can hold a secret only for the environment provider of the [secrets proxy](#secrets).

## Default values

This is the canonical runtime-default register.
JSON examples serialize these values; they do not create separate definitions.
Deployment identifiers and schema versions are not performance targets.

| Name | Default | Unit | Configuration key | Meaning |
| --- | --- | --- | --- | --- |
| CONFIG_SCHEMA | 1 | version | schema_version | Initial configuration contract |
| SYSTEM_NAME | gustaw_rag_worker | name | system_name | Project identity |
| LAN_BIND_IP | 192.0.2.15 | IPv4 address | deployment.lan_ip | Documentation-only host address |
| LAN_ALLOWED_CIDR | 192.0.2.0/24 | CIDR | deployment.lan_cidr | Documentation-only client network |
| MCP_PORT | 8443 | TCP port | mcp.port | Sole published application port |
| MCP_PROTOCOL | 2025-11-25 | protocol version | mcp.protocol | Deliberate compatibility baseline |
| MCP_CONTAINER_HOST | 0.0.0.0 | address | mcp.listen_host | Container listener, constrained by host publish address |
| MCP_PATH | /mcp | path | mcp.path | MCP transport endpoint |
| MCP_PUBLIC_URL | https://gustaw-rag-worker.example.invalid:8443/mcp | URL | mcp.public_url | Dummy certificate and client identity |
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
| VAULT | empty | name | credentials.vault | Name of the vault, e.g. `vault-rag_worker`. `dependencies.txt` gives its folder. Empty: secrets from the environment |
| MCP_TOKEN_MIN_CHARACTERS | 43 | characters | Internal | Minimum length of a given MCP bearer token |
| TOKEN_TTL | 90 | days | mcp.token_ttl_days | Maximum baseline token lifetime |
| MCP_REQUEST_BYTES | 1048576 | bytes | mcp.request_bytes | Maximum request size |
| MCP_REQUEST_TIMEOUT | 60 | s | mcp.request_timeout_seconds | Authenticated request deadline |
| MCP_CONCURRENT_REQUESTS | 2 | requests | mcp.concurrent_requests_per_principal | Concurrent requests per principal |
| BACKUP_COMMAND_TIMEOUT | 3600 | s | Internal | Backup subprocess deadline |
| BACKUP_OUTPUT_MAX | 1048576 | bytes | Internal | Backup command output limit |
| BACKUP_COPY_BLOCK | 1048576 | bytes | Internal | Artifact copy block |
| MCP_REQUEST_RATE | 60 | requests/minute/principal | mcp.requests_per_minute_per_principal | Rate ceiling |
| READ_MAX_CHARS | 16000 | characters | mcp.read_max_characters | Bounded document read |
| CHUNK_TOKENS | 512 | tokens | rag.chunk_tokens | Target chunk size |
| CHUNK_OVERLAP | 64 | tokens | rag.chunk_overlap | Adjacent chunk overlap |
| SEARCH_LIMIT | 10 | results | rag.search_default_limit | Default page size |
| SEARCH_MAX_LIMIT | 50 | results | rag.search_max_limit | Maximum page size |
| CANDIDATE_LIMIT | 100 | candidates/channel | rag.candidate_limit | Fusion input bound |
| RRF_K | 60 | rank constant | rag.rrf_k | Reciprocal rank fusion offset |
| POLL_INTERVAL | 300 | s | worker.poll_seconds | Source poll interval |
| RECONCILE_INTERVAL | 86400 | s | worker.reconcile_seconds | Complete inventory interval |
| FILE_STABLE_WINDOW | 60 | s | worker.file_stable_seconds | Recording stability window |
| MISSING_SCANS | 2 | scans | worker.missing_complete_scans | Complete absent scans before inferred removal |
| SOURCE_ACCESS_TTL | 86400 | s | worker.source_access_ttl_seconds | Maximum unverified collection access age |
| WORKER_CONCURRENCY | 2 | jobs | worker.concurrency | Global extraction workers |
| MODEL_CONCURRENCY | 1 | requests | worker.model_concurrency | Shared model work ceiling |
| JOB_ATTEMPTS | 6 | attempts | worker.attempts | Includes first attempt |
| BACKOFF_INITIAL | 5 | s | worker.backoff_initial_seconds | Retry delay base |
| BACKOFF_MAX | 900 | s | worker.backoff_max_seconds | Local retry delay ceiling |
| JOB_LEASE | 120 | s | worker.lease_seconds | Claim lifetime without renewal |
| LEASE_RENEW | 30 | s | worker.lease_renew_seconds | Claim renewal interval |
| HTTP_TIMEOUT | 60 | s | worker.http_timeout_seconds | Ordinary dependency request timeout |
| MODEL_TIMEOUT | 600 | s | worker.model_timeout_seconds | Generation deadline |
| AUDIO_TIMEOUT | 14400 | s | worker.audio_timeout_seconds | Long recording request deadline |
| QUEUE_HIGH_WATER | 10000 | jobs | worker.queue_high_water | Discovery backpressure threshold |
| SOURCE_MAX_BYTES | 33554432 | bytes | worker.source_max_bytes | Maximum source object |
| SOURCE_MEMORY_CEILING | 67108864 | bytes | validation ceiling | Maximum buffered source size |
| IMAGE_MAX_PIXELS | 40000000 | pixels | worker.image_max_pixels | Decoder memory defense |
| AUDIT_RETENTION | 30 | days | worker.audit_retention_days | Redacted audit lifetime |
| OBSOLETE_RETENTION | 7 | days | worker.obsolete_version_retention_days | Old version rollback and garbage-collection delay |
| MODEL_CLOUD_ALLOWED | false | boolean | models.cloud_allowed | No cloud model disclosure by default |
| SUMMARY_OUTPUT_TOKENS | 512 | tokens | models.summary_output_tokens | Summary output bound |
| BROKER_URL | https://host.docker.internal:38443 | URL | models.broker.base_url | Dummy host bridge dependency |
| BROKER_AGENT | rag-local-example | name | models.broker.agent | Dedicated tool-disabled profile |
| OPENCODE_URL | http://host.docker.internal:4096 | URL | models.opencode.base_url | Optional direct adapter |
| LM_STUDIO_URL | http://192.0.2.18:1234/v1 | URL | models.lm_studio.base_url | Dummy local-network model server |
| OLLAMA_URL | http://host.docker.internal:11434 | URL | models.ollama.base_url | Local embeddings and optional text model |
| EMBEDDING_MODEL | embeddinggemma | model ID | models.ollama.embedding_model | Candidate; validate availability and quality |
| EMBEDDING_DIMENSIONS | 768 | dimensions | models.ollama.embedding_dimensions | Candidate profile; reject runtime mismatch |
| AUDIO_URL | http://host.docker.internal:38445 | URL | audio.base_url | Local transcription service |
| AUDIO_PART_BYTES | 24000000 | bytes | audio.part_max_bytes | Conservative encoded upload bound |
| AUDIO_OVERLAP | 2 | s | audio.overlap_seconds | Cross-part timestamp overlap |
| ALLOW_INCOMPLETE_DIARIZATION | false | boolean | audio.allow_incomplete_diarization | Keep complete-audio requirement strict |
| NEXTCLOUD_URL | https://nextcloud.example.invalid | URL | sources.nextcloud.base_url | Dummy AIO frontend |
| BACKUP_INTERVAL | 86400 | s | backup.interval_seconds | Scheduled snapshot interval |
| BORG_REPOSITORY | /backup/borg/gustaw_rag_worker | path | backup.repository | Dedicated archive repository |
| BORG_ENCRYPTION | repokey-blake2 | Borg mode | backup.encryption | Borg stable-series encrypted repository |
| KEEP_DAILY | 7 | archives | backup.keep_daily | Daily retention buckets |
| KEEP_WEEKLY | 4 | archives | backup.keep_weekly | Weekly retention buckets |
| KEEP_MONTHLY | 6 | archives | backup.keep_monthly | Monthly retention buckets |
| BACKUP_CHECK_INTERVAL | 7 | days | backup.check_interval_days | Archive and repository check interval |
| RESTORE_DRILL_INTERVAL | 30 | days | backup.restore_drill_days | Isolated restore drill interval |
| ARCHIVE_PREFIX | gustaw_rag_worker- | prefix | backup.archive_prefix | Dedicated retention selection |
| APP_MEMORY_LIMIT | 2g | Compose memory | compose.services.app.mem_limit | Initial cap excluding model services |
| DB_MEMORY_LIMIT | 4g | Compose memory | compose.services.db.mem_limit | Initial database cap |
| BACKUP_MEMORY_LIMIT | 1g | Compose memory | compose.services.backup.mem_limit | Initial backup cap |
| APPLICATION_UID | 10001 | UID/GID | compose.services.app.user | Non-root application identity |
| APP_HEALTH_INTERVAL | 30 | s | compose.services.app.healthcheck.interval | Application health interval |
| HEALTH_TIMEOUT | 5 | s | compose.services.*.healthcheck.timeout | Health command timeout |
| APP_HEALTH_RETRIES | 3 | attempts | compose.services.app.healthcheck.retries | Application health failure threshold |
| DB_HEALTH_INTERVAL | 10 | s | compose.services.db.healthcheck.interval | Database health interval |
| DB_HEALTH_RETRIES | 6 | attempts | compose.services.db.healthcheck.retries | Database health failure threshold |
| CLOUD_REQUEST_CAP | 0 | requests/day | models.cloudflare.daily_request_cap | Cloud route disabled until configured |

The JSON example supplies all source endpoints, account templates, model labels, paths, and table names.
Google service endpoints are real public API addresses; account and project values are dummy values.
The `REPLACE_*` system strings are placeholders, not authorized existing vault system names.
Only `RAZER18 LM Studio` comes from the repository's approved system-name register.
Its configured field is a proposed contract, not a claim that the vault contains that field.

## Secrets

### Secrets proxy

The worker reads each secret through its copy of [secrets_proxy.py](../src/gustaw_rag_worker/secrets_proxy.py).
The reference code is [secrets_proxy.py](../../../../maya/tools/auth/src/secrets_proxy.py) of maya-agent-kit.
Do not change the copy. Change the reference code, then copy it again.

The section `credentials` has two keys:

- `vault`: the name of the vault. An empty text selects the environment provider.
- `secrets`: a map of logical secret names to `{entry, key, env}`.

`entry` is the vault system. `key` is the field of that system. `env` is the environment variable.
A vault system with more than one field gives more than one secret: one secret for each field.
Each configuration key that needs a secret names its logical secret, e.g. `database.password_secret`.

| Secret | Configuration key | Variable |
| --- | --- | --- |
| `database_password` | `database.password_secret` | `GUSTAW_RAG_WORKER_DATABASE_PASSWORD` |
| `database_backup_password` | `database.backup_password_secret` | `GUSTAW_RAG_WORKER_DATABASE_BACKUP_PASSWORD` |
| `database_admin_password` | CLI option `--admin-secret` | `GUSTAW_RAG_WORKER_DATABASE_ADMIN_PASSWORD` |
| `mcp_tls_private_key` | `mcp.tls_private_key_secret` | `GUSTAW_RAG_WORKER_MCP_TLS_PRIVATE_KEY` |
| `mcp_reader_token` | CLI option `--token-secret` | `GUSTAW_RAG_WORKER_MCP_READER_TOKEN` |
| `cursor_signing_key` | `rag.cursor_key_secret` | `GUSTAW_RAG_WORKER_CURSOR_SIGNING_KEY` |
| `nextcloud_username`, `nextcloud_app_password` | `sources.nextcloud.username_secret`, `app_password_secret` | `GUSTAW_RAG_WORKER_NEXTCLOUD_USERNAME`, `GUSTAW_RAG_WORKER_NEXTCLOUD_APP_PASSWORD` |
| `google_personal_client_id`, `_client_secret`, `_refresh_token` | `client_id_secret`, `client_secret_secret`, `refresh_token_secret` of an account | `GUSTAW_RAG_WORKER_GOOGLE_PERSONAL_CLIENT_ID`, `_CLIENT_SECRET`, `_REFRESH_TOKEN` |
| `broker_username`, `broker_password` | `models.broker.username_secret`, `password_secret` | `GUSTAW_RAG_WORKER_BROKER_USERNAME`, `GUSTAW_RAG_WORKER_BROKER_PASSWORD` |
| `opencode_username`, `opencode_password` | `models.opencode.username_secret`, `password_secret` | `GUSTAW_RAG_WORKER_OPENCODE_USERNAME`, `GUSTAW_RAG_WORKER_OPENCODE_PASSWORD` |
| `lm_studio_api_key` | `models.lm_studio.api_key_secret` | `GUSTAW_RAG_WORKER_LM_STUDIO_API_KEY` |
| `ollama_api_key` | `models.ollama.api_key_secret` (optional) | `GUSTAW_RAG_WORKER_OLLAMA_API_KEY` |
| `audio_api_key` | `audio.api_key_secret` (optional) | `GUSTAW_RAG_WORKER_AUDIO_API_KEY` |
| `borg_passphrase` | `backup.passphrase_secret` | `GUSTAW_RAG_WORKER_BORG_PASSPHRASE` |

The `REPLACE_*` entries are placeholders, not authorized existing vault system names.
Only `RAZER18 LM Studio` comes from the repository's approved system-name register.
Its configured key is a proposed contract, not a claim that the vault contains that key.

Each process reads the secrets of its command at its start, and only these secrets.
A missing, locked or empty secret stops the process. There is no fallback to the other provider.
The `app` role reads the secrets of the database, TLS, cursor, and the enabled sources and model routes.
The `backup` role reads the backup database password and the Borg passphrase only.

### Vault provider

The configuration names a vault, e.g. `vault-rag_worker`.
[dependencies.txt](../dependencies.txt) finds the vault and maya-agent-kit by name (rule `submodule-dependencies`).
The worker finds them with its unchanged copy [dependencies.py](../src/gustaw_rag_worker/dependencies.py).
The proxy loads `credstore` from `tools/auth` of maya-agent-kit. The image holds no part of maya-agent-kit.
A host with a vault mounts the vault and the vault tool in the image. See [DESIGN.md](DESIGN.md) section 9.
The vault tool needs `cryptography` and `keyring`. [requirements.txt](../requirements.txt) pins them.
The vault tool writes `access.log`; its mounted home therefore needs controlled write access.
No runtime process performs vault enrollment or administrative key changes.

### Environment provider

The configuration names no vault. Each secret comes from its variable `env`.
Alternatively, the variable `<env>_FILE` gives a file that contains the secret.
Give a value of more than one line, e.g. the TLS private key, with `<env>_FILE`.
The provider removes both variables after it reads them. Thus child processes do not get the secrets.
Compose gives the variables of each role with its own `env_file`.

### Secrets that the worker does not make

The worker never writes, creates, generates, rotates, or stores a secret.
The operator makes each secret outside the worker and puts it into the vault or the environment.
This includes the Google refresh token, the MCP bearer tokens, and the passwords of the database roles.

### OAuth lifecycle

Use per-user OAuth authorization for each Google account.
Enable Gmail, Drive, and Docs APIs in the configured Google Cloud project.
Request only the scopes in the example configuration.
Drive metadata scope supports discovery; Docs read-only scope supplies document content.
Do not use service accounts for ordinary consumer Gmail accounts.

The operator gets the OAuth client and the refresh token of each account outside the worker.
Put the client ID, the client secret, and the refresh token into the vault or the environment.
The worker reads them as given secrets. It has no consent command and no OAuth callback listener.

Access tokens stay in memory and are refreshed before expiry.
The worker never stores a refresh token.
If authorization returns a replacement refresh token, the worker blocks that account.
The operator then replaces the given refresh token and restarts the worker.
Treat `invalid_grant` as blocked authorization; do not repeat futile refresh attempts.
Consent configuration and test-mode token lifetime must pass the deployment gate.
See [Google native-app OAuth](https://developers.google.com/identity/protocols/oauth2/native-app).

### Special consumers

The PostgreSQL container receives an operator-provisioned bootstrap password through a mounted secret file.
Mount that file from host tmpfs; remove it after database roles are initialized.
The operator creates the application and backup roles and their passwords with PostgreSQL tools.
The `migrate` command does not set a password. It restricts the existing roles and makes the schema.
Runtime connections use the role passwords that the secrets proxy gives.
The database must never use trust authentication as a shortcut.

Borg receives its passphrase through a protected file descriptor supported by the selected Borg release.
Do not put the passphrase in a command argument or environment variable.
Export the Borg recovery key through an operator-controlled procedure.
Keep the recovery key and passphrase outside the backup drive's failure domain.
TLS private keys are materialized only in process memory or a private runtime tmpfs file.
The public certificate and trusted CA files may be ordinary read-only configuration files.

## Capability and startup validation

Validate DNS resolution, certificates, access rights, and disk identity before source work.
Check database schema and vector dimensions before retrieval readiness.
Verify transcription timestamps and diarization using a known audio fixture.
Verify vision input using an image fixture with visible text and distinct objects.
Verify embeddings with deterministic dimension and non-finite-value checks.
Verify model context limits, local-only routing, and disabled agent tools.
Record capability results with dependency version and configuration hash.

A dummy or inaccessible optional route stays disabled.
A missing required capability blocks its source pipeline and appears in local status.
A missing MCP TLS key or authentication setup prevents the LAN listener from starting.
