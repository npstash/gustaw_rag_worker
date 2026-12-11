# Quality Attribute Scenarios — gustaw_rag_worker

The scenarios are release targets. [DESIGN.md](DESIGN.md) defines the runtime values.

## QAS-001 — Freshness

- **Quality attribute:** Timeliness.
- **Source of stimulus:** A source account or local producer.
- **Stimulus:** A supported object appears or changes.
- **Environment:** Healthy dependencies, empty backlog, and objects within configured limits.
- **Artifact:** Connectors, queue, and publication pipeline.
- **Response:** Discover the object, process it, and publish its current evidence.
- **Response measure:** Discovery occurs within DISCOVERY_TARGET (600 s).
- **Response measure:** Text or photo publication occurs within PUBLICATION_TARGET (1200 s), excluding provider throttling.
- **Verification (test):** Timestamp source changes, durable events, and publication for each connector.
- **Related requirements:** REQ-001–009, REQ-020, REQ-040.
- **Related ADR:** none.

Audio processing has no unmeasured real-time guarantee.
Record queue wait, recording duration, transcription time, and publication delay separately.
A blocked diarization stage does not count as successful publication.

## QAS-002 — Retrieval latency

- **Quality attribute:** Performance.
- **Source of stimulus:** Authorized agents.
- **Stimulus:** Concurrent search requests.
- **Environment:** Warm models, EVAL_CHUNKS (100000 chunks), EVAL_CLIENTS (5 clients), and active imports.
- **Artifact:** MCP gateway, embedding adapter, and RAG database.
- **Response:** Return bounded authorized evidence with citations.
- **Response measure:** End-to-end search latency p95 is at most SEARCH_P95 (3 s).
- **Response measure:** Lexical fallback p95 is at most LEXICAL_P95 (1 s).
- **Verification (test):** Measure from the LAN client; include query embedding and authorization time.
- **Related requirements:** REQ-020–021, REQ-027, REQ-042.
- **Related ADR:** none.

Record target host hardware, storage, model location, model digest, corpus distribution, and cache state with results.
Cold model loading is reported separately and cannot be hidden inside a warm result.
If exact vector retrieval fails this target, evaluate a filtered approximate index before changing the design.

## QAS-003 — Security boundary

- **Quality attribute:** Confidentiality and authorization.
- **Source of stimulus:** An unauthenticated or underprivileged LAN client.
- **Stimulus:** A request for another account's content, metadata, count, status, or original reference.
- **Environment:** Multiple accounts, overlapping text, valid IDs, and malicious prompts.
- **Artifact:** Gateway, retrieval queries, model routes, and container network.
- **Response:** Deny unauthorized access without revealing resource existence.
- **Response measure:** Unauthorized disclosures equal SECURITY_FAILURES_ALLOWED (0 disclosures).
- **Response measure:** Unexpected published project ports equal SECURITY_FAILURES_ALLOWED (0 ports).
- **Verification (test):** Test direct IDs, filters, pagination, stale tokens, DNS rebinding, and network scans.
- **Related requirements:** REQ-025–031.
- **Related ADR:** none.

## QAS-004 — Recoverability

- **Quality attribute:** Durability and recoverability.
- **Source of stimulus:** Primary disk loss.
- **Stimulus:** Restore onto clean storage from the separate backup disk.
- **Environment:** EVAL_BACKUP_DATA (100 GiB), working backup media, and available recovery credentials.
- **Artifact:** Borg archives, database dumps, artifacts, and release metadata.
- **Response:** Restore consistent state, reconcile sources, and resume authenticated retrieval.
- **Response measure:** The last successful recovery point is at most RPO_TARGET (24 h) old under normal backup operation.
- **Response measure:** Local data restoration completes within RTO_TARGET (4 h).
- **Response measure:** Active references with missing or corrupt artifacts equal SECURITY_FAILURES_ALLOWED (0 references).
- **Verification (test):** Restore without the primary disk; record transfer speed and all validation results.
- **Related requirements:** REQ-034–038.
- **Related ADR:** none.

External authorization and source outages can delay safe production activation beyond local restoration.
Record that delay separately; do not claim the full activation target passed during such an outage.
Backups that exceed their interval fail the recovery-point target and require capacity changes.

## QAS-005 — Crash consistency and bounded recovery

- **Quality attribute:** Reliability.
- **Source of stimulus:** Process termination or dependency timeout.
- **Stimulus:** Terminate work around cursor commits, blob renames, model calls, and publication transactions.
- **Environment:** Repeated pages, expired leases, delayed responses, and concurrent source deletion.
- **Artifact:** Event repository, artifacts, jobs, and active versions.
- **Response:** Recover unfinished work and preserve one coherent visible version.
- **Response measure:** Duplicate visible chunks and dangling active references equal SECURITY_FAILURES_ALLOWED (0 records).
- **Response measure:** Expired work becomes eligible within RECOVERY_TARGET (180 s) after database recovery.
- **Verification (test):** Inject faults before and after each durable boundary; check database invariants.
- **Related requirements:** REQ-022–024, REQ-039–041.
- **Related ADR:** none.

## QAS-006 — Retrieval and extraction usefulness

- **Quality attribute:** Functional quality.
- **Source of stimulus:** A curated evaluation corpus and query set.
- **Stimulus:** Questions with known relevant evidence and distractor documents.
- **Environment:** Polish and English data, all source types, and account-separated duplicate content.
- **Artifact:** Extraction, summaries, chunking, embeddings, and retrieval.
- **Response:** Return supported evidence and valid original references.
- **Response measure:** Recall at EVAL_TOP_K (10 results) is at least RECALL_TARGET (0.85 fraction).
- **Response measure:** Citation validity equals CITATION_TARGET (1.0 fraction).
- **Response measure:** Human-rated summary claim support is at least SUPPORT_TARGET (0.95 fraction).
- **Response measure:** Diarization error rate is at most DIARIZATION_TARGET (0.25 fraction) on annotated consented audio.
- **Verification (test):** Use EVAL_QUERIES (100 queries) with source-balanced relevance labels and saved model profiles.
- **Related requirements:** REQ-010–018, REQ-021.
- **Related ADR:** none.

Document the diarization scorer, overlap treatment, and alignment policy in the evaluation report.
Score partial speaker labels honestly; unavailable diarization fails the audio release gate.
Generated photo descriptions must retain uncertainty and must not identify people by unsupported inference.

## QAS-007 — Resource and dependency isolation

- **Quality attribute:** Resource control and availability.
- **Source of stimulus:** Large backlogs and slow external dependencies.
- **Stimulus:** Fill queues and stall model requests while another connector remains healthy.
- **Environment:** Configured memory caps and shared target host services.
- **Artifact:** Scheduler, database, media decoder, and model router.
- **Response:** Apply backpressure, keep bounded memory, and continue unrelated source discovery.
- **Response measure:** Process memory stays within the configured container limits.
- **Response measure:** Healthy connector discovery remains within DISCOVERY_TARGET (600 s).
- **Response measure:** Cloud requests under local-only policy equal SECURITY_FAILURES_ALLOWED (0 requests).
- **Verification (test):** Saturate each stage and inspect queue fairness, memory, and outbound request records.
- **Related requirements:** REQ-019, REQ-034, REQ-041–042.
- **Related ADR:** none.

## QAS-008 — Backup failure visibility

- **Quality attribute:** Operability.
- **Source of stimulus:** Missing backup media or archive corruption.
- **Stimulus:** A scheduled backup or verification fails.
- **Environment:** Healthy primary storage and ongoing imports.
- **Artifact:** Backup scheduler and local status.
- **Response:** Preserve previous archives, suppress prune, and report stale recovery readiness.
- **Response measure:** Status changes within FAILURE_STATUS_TARGET (60 s) after the failure is detected.
- **Verification (test):** Remove backup access and inject a corrupt isolated archive.
- **Related requirements:** REQ-035–038, REQ-043.
- **Related ADR:** none.

## Scenario register

| ID | Attribute | Measure | ADR | Test |
| :-: | :-: | :-: | :-: | :-: |
| QAS-001 | Freshness | DISCOVERY_TARGET, PUBLICATION_TARGET | — | M-01, M-02, M-03, M-04 |
| QAS-002 | Performance | SEARCH_P95, LEXICAL_P95 | — | M-06 |
| QAS-003 | Security | SECURITY_FAILURES_ALLOWED | — | M-07, M-08, M-13 |
| QAS-004 | Recovery | RPO_TARGET, RTO_TARGET | — | M-10 |
| QAS-005 | Reliability | RECOVERY_TARGET | — | M-05 |
| QAS-006 | Retrieval quality | RECALL_TARGET, CITATION_TARGET, SUPPORT_TARGET, DIARIZATION_TARGET | — | M-01, M-02, M-04, M-06 |
| QAS-007 | Resource isolation | DISCOVERY_TARGET, container memory limits | — | M-09, M-12, `tests/qas/` |
| QAS-008 | Operability | FAILURE_STATUS_TARGET | — | M-11, M-14 |

## Default values

These values are evaluation targets. The configuration has no key for them.

| Name | Default | Unit | Configuration key | Meaning |
| --- | --- | --- | --- | --- |
| DISCOVERY_TARGET | 600 | s | — | Healthy source discovery bound |
| PUBLICATION_TARGET | 1200 | s | — | Text and photo publication bound |
| EVAL_CHUNKS | 100000 | chunks | — | Retrieval benchmark corpus |
| EVAL_CLIENTS | 5 | clients | — | Concurrent benchmark load |
| SEARCH_P95 | 3 | s | — | Warm hybrid search latency |
| LEXICAL_P95 | 1 | s | — | Lexical fallback latency |
| SECURITY_FAILURES_ALLOWED | 0 | failures | — | No accepted security or integrity failures |
| EVAL_BACKUP_DATA | 100 | GiB | — | Restore benchmark dataset |
| RPO_TARGET | 24 | h | — | Normal maximum data recovery age |
| RTO_TARGET | 4 | h | — | Local restore duration target |
| RECOVERY_TARGET | 180 | s | — | Expired job recovery eligibility |
| EVAL_TOP_K | 10 | results | — | Recall cutoff |
| RECALL_TARGET | 0.85 | fraction | — | Minimum retrieval recall |
| CITATION_TARGET | 1.0 | fraction | — | Correct resolvable source references |
| SUPPORT_TARGET | 0.95 | fraction | — | Evidence-supported summary claims |
| DIARIZATION_TARGET | 0.25 | fraction | — | Maximum diarization error rate |
| EVAL_QUERIES | 100 | queries | — | Minimum quality query set |
| FAILURE_STATUS_TARGET | 60 | s | — | Failure reporting delay |
