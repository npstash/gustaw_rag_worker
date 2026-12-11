# Sources and evidence — gustaw_rag_worker

Research date: 2026-11-16.
External documentation supports protocol facts, not the availability of the operator's deployed services.
Pinned versions and live contract probes remain release requirements.

## Workspace evidence

| Source | Verified observation |
| --- | --- |
| Agent Broker README | Deployment verification excludes a working agent behind the broker |
| Agent Broker DESIGN | Custom session API, Basic authentication, SSE, and limited command deduplication |
| Audio DESIGN | OpenAI-compatible transcription with diarization extensions and volatile async jobs |
| Vault README | `credstore` contract, secrets proxy, clone keys, enrollment, and access-log writes |
| SDD workflow | Full SDD structure and verification phases |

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
