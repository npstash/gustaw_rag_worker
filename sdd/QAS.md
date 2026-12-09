# Quality Attribute Scenarios

## QAS-001 — Freshness

- **Quality attribute:** Timeliness.
- **Source of stimulus:** A source account or a local producer.
- **Stimulus:** A supported object appears or changes.
- **Environment:** Healthy dependencies, an empty queue, and objects within the configured limits.
- **Artifact:** Source connectors, job queue, and publication pipeline.
- **Response:** The worker discovers the object and publishes its current evidence. Incomplete diarization does not qualify as complete audio publication.
- **Response measure:** Discovery takes at most DISCOVERY_TARGET (600 s). Text or photo publication takes at most PUBLICATION_TARGET (1200 s), excluding provider throttling.
- **Related ADR:** —
- **Verification (test):** [Q-01](STP.md#q-01) (REQ-001–009, REQ-020, REQ-040). Measure the source change, durable event, and publication times for each connector. For audio, separate queue delay, recording duration, transcription time, and publication delay.

## QAS-002 — Retrieval latency

- **Quality attribute:** Performance.
- **Source of stimulus:** Authorized LAN agents.
- **Stimulus:** Agents search concurrently during imports.
- **Environment:** Warm models, EVAL_CHUNKS (100000 chunks), EVAL_CLIENTS (5 clients), and active imports.
- **Artifact:** MCP gateway, embedding adapter, and RAG database.
- **Response:** The service returns bounded authorized evidence with citations.
- **Response measure:** The 95th percentile of end-to-end search latency stays within SEARCH_P95 (3 s). Lexical fallback stays within LEXICAL_P95 (1 s) at the same percentile.
- **Related ADR:** —
- **Verification (test):** [Q-02](STP.md#q-02) (REQ-020–021, REQ-027, REQ-042). Measure from the LAN client and include authorization and query embedding. Distinguish cold loads from warm searches. Identify the hardware, storage, model location, model digest, corpus distribution, and cache state.

## QAS-003 — Security boundary

- **Quality attribute:** Confidentiality and authorization.
- **Source of stimulus:** A LAN client without the required credentials or permissions.
- **Stimulus:** The client requests another account’s content, metadata, counts, status, or original references.
- **Environment:** Multiple accounts, overlapping text, valid identifiers, and malicious instructions in source data.
- **Artifact:** MCP gateway, retrieval queries, model routes, and container network.
- **Response:** The service denies access and conceals the existence of unauthorized resources.
- **Response measure:** Unauthorized disclosures equal SECURITY_FAILURES_ALLOWED (0 disclosures). Unexpected published ports equal SECURITY_FAILURES_ALLOWED (0 ports).
- **Related ADR:** —
- **Verification (test):** [Q-03](STP.md#q-03) (REQ-025–031). Check direct identifiers, filters, pagination, stale tokens, DNS rebinding, and reachable LAN ports.

## QAS-004 — Recoverability

- **Quality attribute:** Durability and recoverability.
- **Source of stimulus:** Loss of the primary disk.
- **Stimulus:** The operator restores data to clean storage from the separate backup disk.
- **Environment:** EVAL_BACKUP_DATA (100 GiB), working backup media, and available recovery credentials.
- **Artifact:** Borg archives, database dumps, artifacts, and release metadata.
- **Response:** The system restores consistent data, reconciles sources, and resumes authenticated retrieval.
- **Response measure:** During normal backup operation, recovery point age stays within RPO_TARGET (24 h). A backup that exceeds the configured interval misses the recovery point target. This condition requires a change in capacity. Local restoration takes at most RTO_TARGET (4 h). Missing or corrupt artifacts in active references equal SECURITY_FAILURES_ALLOWED (0 references).
- **Related ADR:** —
- **Verification (test):** [Q-04](STP.md#q-04) (REQ-034–038). Restore with the primary disk unavailable. Measure transfer speed and verify references. Measure external authorization and source delays separately from local restoration.

## QAS-005 — Crash consistency and bounded recovery

- **Quality attribute:** Reliability.
- **Source of stimulus:** Process termination or a dependency timeout.
- **Stimulus:** The worker stops around a cursor commit, artifact rename, model call, or publication transaction.
- **Environment:** Repeated pages, expired leases, delayed responses, and a concurrent source deletion.
- **Artifact:** Event repository, artifacts, jobs, and active versions.
- **Response:** The worker recovers unfinished work and preserves one coherent visible version.
- **Response measure:** Duplicate visible chunks and dangling active references equal SECURITY_FAILURES_ALLOWED (0 records). Expired work becomes eligible within RECOVERY_TARGET (180 s) after database recovery.
- **Related ADR:** —
- **Verification (test):** [Q-05](STP.md#q-05) (REQ-022–024, REQ-039–041). Interrupt each durable operation before and after commitment. Check published versions, active references, and the time until a worker can claim expired work.

## QAS-006 — Retrieval and extraction usefulness

- **Quality attribute:** Functional quality.
- **Source of stimulus:** A curated corpus and a set of evaluation questions.
- **Stimulus:** An agent asks questions with known evidence among irrelevant documents.
- **Environment:** Polish and English data from all source types, with duplicate content in separate accounts.
- **Artifact:** Extraction, summaries, chunking, embeddings, and retrieval.
- **Response:** The service returns supported evidence with valid original references. Photo descriptions preserve uncertainty and exclude unsupported identification of people.
- **Response measure:** Recall at EVAL_TOP_K (10 results) reaches RECALL_TARGET (0.85 fraction). Citation validity equals CITATION_TARGET (1.0 fraction). Human-rated summary support reaches SUPPORT_TARGET (0.95 fraction). Diarization error stays within DIARIZATION_TARGET (0.25 fraction) on annotated recordings with consent.
- **Related ADR:** —
- **Verification (test):** [Q-06](STP.md#q-06) (REQ-010–018, REQ-021). Use at least EVAL_QUERIES (100 queries) with relevance labels balanced across sources and saved model profiles. Specify the diarization scorer, overlap treatment, and speaker alignment policy. Score partial labels. Missing diarization fails the audio criterion.

## QAS-007 — Resource and dependency isolation

- **Quality attribute:** Resource control and availability.
- **Source of stimulus:** A large backlog and a slow dependency.
- **Stimulus:** Queues fill and model requests stall while another source remains available.
- **Environment:** The target host also runs other services. Container caps are APP_MEMORY_LIMIT (2 GiB), DB_MEMORY_LIMIT (4 GiB), and BACKUP_MEMORY_LIMIT (1 GiB).
- **Artifact:** Scheduler, database, media decoder, and model router.
- **Response:** The scheduler limits new work and continues discovery for healthy sources.
- **Response measure:** Memory stays within each container cap. Healthy sources meet DISCOVERY_TARGET (600 s). Requests to cloud models under a local-only policy equal SECURITY_FAILURES_ALLOWED (0 requests).
- **Related ADR:** —
- **Verification (test):** [Q-07](STP.md#q-07) (REQ-019, REQ-034, REQ-041–042). Saturate each stage. Check scheduling across sources, process memory, and outbound requests.

## QAS-008 — Backup failure visibility

- **Quality attribute:** Operability.
- **Source of stimulus:** Loss of backup media or archive corruption.
- **Stimulus:** A scheduled backup or its verification fails.
- **Environment:** Healthy primary storage and active imports.
- **Artifact:** Backup scheduler and local status interface.
- **Response:** The scheduler preserves earlier archives, suppresses pruning, and reports stale recovery readiness.
- **Response measure:** Status changes within FAILURE_STATUS_TARGET (60 s) after failure detection.
- **Related ADR:** —
- **Verification (test):** [Q-08](STP.md#q-08) (REQ-035–038, REQ-043). Make the backup media unavailable. Repeat with a corrupt isolated archive. Check archive retention and failure status.

## Scenario register

| ID | Attribute | Measure | ADR | Test |
| --- | --- | --- | --- | --- |
| QAS-001 | Timeliness | Discovery and publication times | — | [Q-01](STP.md#q-01) |
| QAS-002 | Performance | Warm search and fallback latency | — | [Q-02](STP.md#q-02) |
| QAS-003 | Confidentiality and authorization | Unauthorized disclosures and unexpected ports | — | [Q-03](STP.md#q-03) |
| QAS-004 | Durability and recoverability | Recovery point age, restore time, and artifact integrity | — | [Q-04](STP.md#q-04) |
| QAS-005 | Reliability | Duplicate chunks, dangling references, and recovery delay | — | [Q-05](STP.md#q-05) |
| QAS-006 | Functional quality | Recall, citation validity, claim support, and speaker error | — | [Q-06](STP.md#q-06) |
| QAS-007 | Resource control and availability | Container memory, discovery delay, and cloud requests | — | [Q-07](STP.md#q-07) |
| QAS-008 | Operability | Delay from failure detection to status change | — | [Q-08](STP.md#q-08) |

## Default values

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
| APP_MEMORY_LIMIT | 2 | GiB | compose.services.app.mem_limit | Initial cap excluding model services |
| DB_MEMORY_LIMIT | 4 | GiB | compose.services.db.mem_limit | Initial database cap |
| BACKUP_MEMORY_LIMIT | 1 | GiB | compose.services.backup.mem_limit | Initial backup cap |
