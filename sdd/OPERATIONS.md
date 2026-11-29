# Operations — gustaw_rag_worker

Status: deployment and recovery procedures for the implemented application.
Complete the release gates in [PLAN.md](PLAN.md) before production activation.
Defaults come from [CONFIGURATION.md](CONFIGURATION.md).

## 1. Host prerequisites

Use containers for the application, database, and backup role.
Use Ubuntu's systemd and mount services for disk availability and startup ordering.
Install additional host packages only when the Docker installation or filesystem tooling requires them.
Borg and database-client packages belong in the common application image.

Mount the primary and backup disks by filesystem UUID, not unstable device names.
Use a Linux filesystem with reliable permissions and atomic rename support.
Verify that both mounts refer to different physical disks.
Set owners for the app, PostgreSQL, and backup subdirectories separately.
Keep recordings read-only to the application.

The host unit that starts Compose must require both configured mounts.
Use `RequiresMountsFor` and a mount-identity preflight before starting the database.
This prevents PostgreSQL from writing into an empty host directory when a USB mount is absent.
Long bind syntax with `create_host_path=false` provides another check, not a substitute for mount validation.
The application and backup roles also verify configured marker files and device identities before writes.

Assumption: the operator can allocate the configured memory limits without starving existing model services.
Measure total host memory and storage throughput before release.
Keep database files on the primary disk initially; move them to internal storage if the measured target fails.
Treat that relocation as a configuration change with a fresh backup and restore check.

## 2. Network layout

Only the app service has a published port: MCP_PORT (8443 TCP).
Bind it to the selected LAN address, never an unrestricted host address.
Terminate TLS inside the application container.
Allow only the intended LAN client range through host firewall rules.
Check Docker's forwarding rules directly; do not assume a general host firewall rule covers published container ports.
Verify IPv4 and IPv6 behavior from another machine.

PostgreSQL uses an internal Docker network without published ports.
The RAG HTTP listener uses application-container loopback.
The backup service has only the internal database network and no listener.
The application also has an outbound network for Google and approved model endpoints.
Do not use host networking, privileged mode, or a mounted Docker socket.

`host.docker.internal` maps to the Linux host gateway in the blueprint.
It cannot reach a dependency that listens only on host loopback.
The existing Gustaw audio design currently uses loopback.
For deployment, attach a containerized dependency to a private Docker network and use its service name.
For a host-native dependency, bind it to a dedicated Docker bridge address and restrict access to the app subnet.
An existing listener on the general LAN is not required for this project.
Do not silently change an existing service's bind address during deployment.

LM Studio on another machine remains an allowed outbound LAN dependency.
Its dummy HTTP address assumes a trusted isolated network.
For untrusted LAN segments, use a verified TLS frontend or an encrypted tunnel.
Google endpoints require TLS certificate validation.
Broker and Nextcloud certificates require trusted CA files; never disable verification.

## 3. One Compose file and reproducible builds

The [blueprint](../deployment/compose.example.yaml) contains app, database, and backup services.
App and backup use the same image tag and build definition.
A Git build context fetches the project source at an immutable commit.
The image holds no part of maya-agent-kit. A host with a vault mounts the vault tool; see [DESIGN.md](DESIGN.md) section 9.
Other existing services remain external dependencies; do not rebuild them unnecessarily.

Compose Git contexts fetch build source; they do not maintain a host Git checkout.
Use BuildKit secrets or SSH forwarding for private repository access.
Never place repository credentials in a Git URL or a build argument.
See [Compose build contexts](https://docs.docker.com/reference/compose-file/build/).

The release lock must record source commits, dependency commits, base-image digests, database-image digest, and package versions.
It must also record MCP SDK compatibility, Borg release series, and PostgreSQL client/server compatibility.
Do not invent immutable digests in the documentation.
A release without resolved pins cannot pass deployment validation.

The blueprint deliberately requires non-secret path variables.
Each role reads only the secrets of its command; see [CONFIGURATION.md](CONFIGURATION.md).
Without a vault, give each role its own env file: `GUSTAW_RAG_WORKER_APP_ENV_FILE`, `GUSTAW_RAG_WORKER_BACKUP_ENV_FILE`, `GUSTAW_RAG_WORKER_ADMIN_ENV_FILE`, `GUSTAW_RAG_WORKER_RECOVERY_ENV_FILE`.
Put only the variables of that role into its file. Give the file the mode 600.
With a vault, add the vault mounts with `compose.override.yaml`.
Validate agreement between Compose ports, mounted paths, and the application configuration before startup.

Keep the host bootstrap secret available only for database initialization and planned administrative recovery.
After initialization, remove its secret declaration and mount from the production copy of the same Compose file.
The PostgreSQL image must be verified to start the initialized volume without that bootstrap input.
The app and backup use their separate restricted database roles thereafter.

### Provisioning sequence

1. Resolve release pins and build-context access.
2. Prepare disk mounts and role-specific directories.
3. Put each secret into the vault or the env files: Google OAuth client and refresh token, dependency secrets, MCP tokens.
4. Provision TLS certificates and trusted CA files.
5. Replace enabled dummy configuration values.
6. Validate host mounts and configuration offline.
7. Build the application image and pull the pinned database image.
8. Start the database. Create the application and backup roles and their passwords with PostgreSQL tools.
9. Restrict the roles and apply schema migrations with `migrate` through the local administrative role.
10. Initialize the Borg repository and export its recovery key.
11. Run dependency capability probes and a small source import.
12. Confirm discovery has registered each source before granting access.
13. Register an MCP principal with its given token and explicit source grants through the local CLI.
14. Verify authenticated retrieval and the negative network checks.
15. Run an initial backup and isolated restore.
16. Enable normal imports and scheduled backups.

Use `./run.sh --help` to inspect the maintenance commands and their options.
The following examples use logical secret names, not secret values:

```text
python -m gustaw_rag_worker config validate --config /run/config/config.json
python -m gustaw_rag_worker doctor --local
python -m gustaw_rag_worker migrate --admin-user USER --admin-secret ADMIN_SECRET
python -m gustaw_rag_worker principal create --id ID --token-secret TOKEN_SECRET --source SOURCE --admin-user USER --admin-secret ADMIN_SECRET
python -m gustaw_rag_worker principal revoke --id ID --admin-user USER --admin-secret ADMIN_SECRET
```

The Compose `maintenance` profile contains the private one-shot `admin` service.
Set `GUSTAW_RAG_WORKER_ADMIN_ENV_FILE` to the env file of the administrative secrets, or use the vault.
Run migration with `docker compose -f deployment/compose.yaml run --rm admin`.
The example secrets `database_admin_password` and `mcp_reader_token` have placeholder entries.

The worker makes no MCP token. Make a random token of at least MCP_TOKEN_MIN_CHARACTERS (43 characters).
Use the URL-safe text of 32 random bytes or more. Put it into the vault or the admin env file.
Give each token its own logical secret name. `principal create` stores only the token digest.
Give the same token to the MCP client through its own secret store.
To change a token, revoke the principal, then register it again with the new token.
After a change of a secret, restart the containers that read it.

Use `docker compose exec app` for non-secret local maintenance.
Use a one-shot common-image service for bootstrap or restore.
Secret input uses the vault tool or protected files, never CLI values.
A local operator must confirm destructive restore or purge operations at execution time.
Task 1 authorizes design choices, not destruction of existing data.

## 4. Backup scope and consistency

The project owns a dedicated Borg repository on the separate backup disk.
Do not reuse the Nextcloud AIO repository or its repository key.
Use BORG_ENCRYPTION (`repokey-blake2`) with the pinned stable Borg release.
Store the recovery key and passphrase independently from that disk.

| Data | Backup handling |
| --- | --- |
| PostgreSQL state | Consistent logical dump, schema migration version, and role definitions without plaintext passwords |
| Cloud quotas | An online SQLite snapshot preserves the request counters at the backup time. |
| Broker progress | Each session and result file is copied under its command lock. |
| Original captures | Immutable audio, photo, mail, and Docs snapshots referenced by the snapshot manifest |
| Derived data | Extracted text, speaker turns, summaries, chunks, vectors, model-profile metadata |
| Configuration | Non-secret resolved config, release lock, certificates, and source manifests |
| Audit and job state | Database audit records, cursors, jobs, and sanitized operational status |
| Credentials | Separate encrypted credential recovery set provisioned by the operator |
| Model binaries and build caches | Excluded; restore from pinned sources after recovery |
| Temporary files and incomplete downloads | Excluded; reconstruct from durable jobs |

Source servers remain responsible for their complete backups.
The project backs up captured imported content, not unimported mail or the entire Nextcloud installation.
External broker sessions are temporary. Delete them after validated results are stored.
Do not depend on those sessions for recovery.

### Consistent snapshot algorithm

1. Acquire the database maintenance lock and pause new publication transactions.
2. Wait for active publication transactions to finish.
3. Prevent artifact garbage collection and capture the referenced-artifact manifest.
4. Export the same repeatable-read snapshot used to select the artifact manifest.
5. Run the matching `pg_dump` client with that exported snapshot.
6. Keep the exporting transaction open until the dump has completed.
7. Save the dump, manifest, release lock, and hashes in the backup staging folder.
8. Record durable pins for every referenced artifact.
9. Release publication coordination after the complete snapshot set is durable.
10. Archive the snapshot set and pinned artifacts with Borg.
11. Verify the new archive and record its completion timestamp.
12. Release artifact pins after successful archive completion.

The maintenance lock coordinates every writer that changes visible document state or credentials metadata.
Source scans and model calls may continue, but their publication commits wait.
Long snapshot duration is measured during QAS-004; it can require a later physical-backup design.

Immutable blobs permit publication to resume before Borg finishes.
Never back up live PostgreSQL data files as ordinary files.
Never remove pinned blobs after a failed archive.
After coordinator failure, inspect the staging manifest and pin state before cleanup.
Expired pins require a verified orphan check, not blind deletion.

Borg's archive model and command behavior are documented in [Borg create](https://borgbackup.readthedocs.io/en/stable/usage/create.html).

### Credentials and the recovery set

The backup role must not receive the app's plaintext secrets merely to archive them.
The worker keeps no secret. Recover the secrets from the vault or from the operator's own secret store.
Preserve encrypted vault data and a documented independent administrative recovery method.
Keep recovery material outside the primary disk and outside ordinary application access.
The recovery-set manifest records which credential revisions it covers, without secret values.
A changed credential revision marks recovery coverage stale until the operator refreshes that set.
Full recovery readiness requires both the data archive and current credential recovery coverage.
Do not claim that a database dump alone restores credentials.

### Schedule and retention

Create backups every BACKUP_INTERVAL (86400 s), with a catch-up run after missed schedules.
Keep KEEP_DAILY (7 archives), KEEP_WEEKLY (4 archives), and KEEP_MONTHLY (6 archives) by Borg retention buckets.
Apply retention only to ARCHIVE_PREFIX (`gustaw_rag_worker-`).
Run prune only after a successful new archive and verification.
Run compact after successful prune to reclaim storage.
See [Borg prune](https://borgbackup.readthedocs.io/en/stable/usage/prune.html).

Check repository and archive integrity every BACKUP_CHECK_INTERVAL (7 days).
Perform an isolated restore every RESTORE_DRILL_INTERVAL (30 days).
The second local disk protects against primary-disk failure, not theft or loss of the whole machine.
An offline or offsite copy is a future extension; no such protection is claimed here.

## 5. Restore procedure

1. Stop production imports and keep the MCP listener closed.
2. Select a verified archive and matching release lock.
3. Provision clean isolated storage and a compatible database image.
4. Recover Borg credentials through the independent recovery procedure.
5. Verify archive integrity before extraction.
6. Extract into new directories, never over the only surviving dataset.
7. Restore the database dump and immutable artifacts.
8. Restore credential access separately and verify coverage revisions.
9. Check manifest hashes and every active database artifact reference.
10. Invalidate leases and reset unfinished jobs to recoverable states.
11. Keep the restored `.paused` marker and run citation, ACL, and retrieval smoke checks.
12. Revalidate source access and reconcile changes since the snapshot.
13. Keep revoked or unverifiable accounts hidden.
14. Revoke restored MCP principals. Register them again with new tokens that the operator makes.
15. Activate production paths only after all release checks pass.

A backup can contain documents deleted after its snapshot.
Reconciliation must hide these before normal agent access resumes.
When sources are unreachable, keep affected collections hidden unless the operator explicitly chooses an isolated archival review.
An expired Gmail cursor triggers a full inventory rebuild.
A changed embedding profile triggers a rebuild before vector retrieval.

## 6. Observability and fault procedures

Emit structured redacted logs with source ID, job ID, stage, duration, retry state, and correlation ID.
Exclude document bodies, subjects, original filenames, tokens, and complete dependency request URLs from normal logs.
Use hashed source identifiers where operational correlation permits it.
Configure bounded Docker log rotation in the production Compose file.

Track queue depth, oldest pending age, source lag, dependency errors, token failures, disk space, and backup age.
Expose these through local CLI output and authorized source-status MCP responses.
No metrics or health port is published to the LAN.
Health checks distinguish process liveness from dependency readiness.
An unavailable optional source must not create a restart loop.

| Failure | Required action |
| --- | --- |
| Primary disk absent or wrong identity | Stop writes and hide service readiness; create no source-removal events |
| Backup disk absent | Keep imports operating; mark backup stale and skip prune |
| Low disk space | Stop new fetches, preserve durable work, and report the limiting filesystem |
| Google authorization revoked | Block the account and hide its collection; request local reauthorization |
| Rate or quota limit | Honor server delay and preserve source fairness |
| Model unavailable | Retry allowed local routes or wait; never enable cloud implicitly |
| Diarization unsupported | Block complete audio publication; show the capability gap |
| Corrupt artifact | Quarantine its version and restore or refetch from evidence |
| Database unavailable | Stop publication and discovery cursor commits; recover jobs after reconnection |
| Backup integrity failure | Preserve older archives; suppress retention and report failed recovery readiness |
| Source parsing attack | Reject the object with a redacted terminal error; continue unrelated work |

## 7. Upgrade and rollback

Back up before schema migrations.
Build a new pinned application image before changing the running deployment.
Run compatibility checks and migration dry-runs on a restored copy.
Apply transactional migrations where supported.
Do not automatically downgrade database schema or PostgreSQL major versions.
For an incompatible migration, rollback uses the previous image and a compatible restored snapshot.
Keep original source captures so derived indexes can be rebuilt.
Update processing-profile hashes when prompts, extractors, or model identities change.

## 8. Manual release checks

From another LAN machine, confirm that only the MCP port is reachable for this deployment.
Test absent, revoked, expired, wrong, and valid tokens.
Confirm certificate validation and reject the wrong Host or Origin.
Import a recording, photo, mail message, and multi-tab Doc.
Open each result's original reference using an authorized source account.
Restart the worker during extraction and verify duplicate-free recovery.
Disconnect each USB mount in an isolated test setup and verify safe behavior.
Complete a full restore before declaring recovery readiness.

### Implementation entry points

Run commands from the project directory with `./run.sh`. Use the image entrypoint inside Compose.
Use `config validate --example --config <path>` to validate a template.
Use `doctor --config <path>` to obtain the configuration fingerprint.

Use the project's [Compose file](../deployment/compose.yaml) for deployment.
For remote builds, supply this context with a published commit in this workspace repository:

```text
GUSTAW_RAG_WORKER_GIT_CONTEXT=https://github.com/npstash/personal_workspace.git#<commit>:projects/gustaw/gustaw_rag_worker
```

Choose a PostgreSQL image with pgvector and the PostgreSQL major version supported by the image's dump client.
Mount the primary filesystem before starting PostgreSQL.
Create the marker file `.gustaw-rag-worker-storage` inside the primary app directory and the backup root.
Each marker contains its configured marker string.
The backup staging directory must reside on the primary filesystem.
Mount the Linux filesystem UUID links into both application roles as shown in Compose.

Copy [capabilities.example.json](../../../../local/configs/gustaw_rag_worker/capabilities.example.json) beside the configuration as `capabilities.json`.
Record the verified endpoint, model, context limit, expiry, and applicable capabilities after each route passes its fixture.
Set the fingerprint to the value from `doctor`.
The broker and direct OpenCode agents require a dedicated profile with all tools disabled.
The OpenCode adapter supports the v1 session API. Use provider/model syntax for its model identifier.
Cloud routes require explicit permission and a positive daily request limit.
Cloud request counters persist on the primary disk.
Gmail supports the baseline trash/spam exclusion or an empty filter.
Run `worker --once` for one discovery and processing cycle.
Run `serve` for continuous imports and authenticated retrieval.


### Recovery with the primary disk offline

Use the `restore` service from the `recovery` profile.
Mount the surviving archive and an empty restore directory.
Supply the archive configuration and a separate target configuration in `GUSTAW_RAG_WORKER_RECOVERY_CONFIG_DIR`.
Give the secrets of the archive and of the target configuration with `GUSTAW_RAG_WORKER_RECOVERY_ENV_FILE` or a vault.
Connect a fresh PostgreSQL instance with pgvector to the Compose `recovery` network.
Use a dedicated administrative database identity for the isolated restore.
Keep the runtime application and backup roles separate from the owner of the restored objects.
Use its network alias in the target configuration.
Supply the Compose interpolation variables for the deployment in the operator environment.
Run:

```sh
docker compose -f deployment/compose.yaml run --rm --no-deps restore restore \
  --isolated --archive ARCHIVE --target /restore --restore-config /run/config/target.json
```

Complete the release checks against the isolated copy before resuming imports.
