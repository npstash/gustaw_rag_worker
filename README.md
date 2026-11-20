# gustaw_rag_worker

RAG on Ubuntu Server, hosted on the target host.

Implementation includes the worker, PostgreSQL retrieval, authenticated MCP, and Borg recovery.
Run `./run.sh test -q` for the four local verification phases.
Run `./run.sh --help` for maintenance commands.
Use [deployment/compose.yaml](deployment/compose.yaml) for the common image build.
Production activation requires the evidence in the [release gates](sdd/PLAN.md#release-gates).
These gates include credentials, model capability checks, disk identities, and release pins.

The worker imports phone recordings, Nextcloud photos, Gmail messages, and Google Docs.
It creates transcripts, photo descriptions, summaries, and searchable chunks.
An authenticated HTTP MCP endpoint returns evidence with original resource references.

## Documents

| Document | Purpose |
| --- | --- |
| [PRD](sdd/PRD.md) | Goals, scope, and user stories |
| [SRS](sdd/SRS.md) | Required behavior |
| [QAS](sdd/QAS.md) | Measurable quality targets |
| [DESIGN](sdd/DESIGN.md) | Architecture, interfaces, state, and design rationale |
| [CONFIGURATION](sdd/CONFIGURATION.md) | Defaults, dependencies, and credential providers |
| [OPERATIONS](sdd/OPERATIONS.md) | Deployment, backup, restore, and fault procedures |
| [Software test plan](sdd/STP.md) | Automated tests and manual deployment procedures |
| [VERIFICATION](sdd/VERIFICATION.md) | Acceptance checks and requirement coverage |
| [PLAN](sdd/PLAN.md) | Implementation increments and release gates |
| [SOURCES](sdd/SOURCES.md) | External references and local integration evidence |
| [ADL](sdd/ADL.md) | Applied architectural choices |

## Review artifacts

- [Compose blueprint](deployment/compose.example.yaml)
- [Example configuration](../../../local/configs/gustaw_rag_worker/config.example.json)
- [Example credentials](../../../local/configs/gustaw_rag_worker/credentials.example.json)

The examples contain dummy values. They are not production configuration.
The implementation uses the deployment Compose file above. The example blueprint records the original design.
See [implementation status](sdd/IMPLEMENTATION.md) for tested behavior and remaining work.
