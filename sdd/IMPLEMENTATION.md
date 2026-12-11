# Implementation execution plan

Status: the implementation and local automated checks cover the worker and maintenance paths.
Production deployment requires the evidence of the open issues in [DESIGN.md](DESIGN.md) section 11.

## Assignment and review sequence

| Step | Work | Implementation model | Review model | Status |
| --- | --- | --- | --- | --- |
| S-01 | Shared domain contracts, configuration, credentials, durable state, and artifacts | Astra | Sol | Implemented and reviewed |
| S-02 | Project runtime, pinned dependencies, and phased verification runner | Luna | Sol | Implemented and reviewed |
| S-03 | Source connectors and evidence extraction | Sol | Sol | Implemented and reviewed |
| S-04 | Model adapters, pipeline, retrieval, and authenticated MCP | Astra and coordinator | Sol | Implemented and reviewed |
| S-05 | CLI, container build, backup, and deployment integration | Coordinator, Astra, and Sol | Sol | Implemented and reviewed locally |
| S-06 | Cross-module validation, regression fixes, and SDD reconciliation | Coordinator and delegated agents | Sol | Local verification and review complete |

Shared contracts precede their consumers.
Independent modules have separate file ownership.
The reviewer reports defects before a step is marked complete.
The coordinator integrates fixes and reruns affected checks.

## Review requirements

- Publication validates the lease fence, lease expiry, and current source generation in one transaction.
- Complete scan epochs distinguish source deletion from interrupted discovery.
- Every read applies account and source authorization.
- Backup pins protect immutable artifacts before garbage collection is enabled.
- Model routes fail closed when capability or content isolation cannot be established.
- Test fixtures use fake data and store generated artifacts under `.local_assets/`.

## Runtime validation boundary

Unit and local functional checks do not prove compatibility with the operator's live services.
Missing deployment facts remain release gates.
No source-account credentials or production vault actions are needed for this implementation stage.

The local suite uses PostgreSQL with pgvector and an encrypted Borg repository.
It restores evidence, quota counters, and broker checkpoints after removing the test primary directory.
The Compose file passed YAML parsing. The Docker build and service startup require a Docker-enabled host.
Live source authorization, model output, USB identity, LAN reachability, and target host performance require target acceptance.
