# Implementation plan — gustaw_rag_worker

The implementation covers the increments below.
Local checks do not establish release acceptance.

## Increments

| Increment | Deliverable | Acceptance exit |
| --- | --- | --- |
| I-01 | Typed configuration, secrets proxy, schema, durable jobs, and container skeleton | AT-05 provider-independent cases; AT-08 secret providers; AT-11 validation |
| I-02 | Local recordings, audio adapter, stable-file detection, and speaker evidence | AT-01 and audio capability gate |
| I-03 | Nextcloud connector, image normalization, and vision adapter | AT-02 and vision capability gate |
| I-04 | Per-account Google OAuth, Gmail history, Drive discovery, and Docs extraction | AT-03 and AT-04 |
| I-05 | Summaries, version publication, embeddings, hybrid retrieval, and authenticated MCP | AT-06, AT-07, and model-containment checks |
| I-06 | Compose build, host preflight, Borg snapshots, restore, and operational commands | AT-09, AT-10, AT-11, and all QAS scenarios |

Implement contracts and verified fakes before their consumers.
Keep all source connectors independent from model-provider implementations.
Keep actual host configuration outside source-controlled examples.

## Risks and selected responses

| Risk | Selected response |
| --- | --- |
| Audio API compatibility does not imply diarization | Verify extensions and speaker output; block incomplete publication by default |
| The named Qwen models may lack vision | Use a separately verified vision route |
| Existing OpenCode contract differs from broker design | Bind adapters to deployed contracts and test them |
| Free cloud quotas or model names change | Keep routes optional with explicit caps and no silent fallback |
| Local exact vector search misses latency targets | Benchmark first; evaluate filtered approximate indexing if required |
| An agent route can execute document instructions | Disable tools at the provider boundary and reject unenforceable profiles |
| USB storage disappears | Check mount identity before writes and suppress false deletions |
| A restored archive contains revoked content | Reconcile source permissions before opening retrieval |
| A token-only MCP profile excludes some clients | Declare the compatibility target and test the selected clients |
| Connected backup disk is vulnerable to host compromise | Separate role access; retain the documented lack of offline disaster protection |

## Baseline completion criteria

- The Gustaw project exists with the full SDD document set.
- All requested source, model, credential, backup, and deployment concerns have specified behavior.
- Missing deployment facts have explicit fail-closed gates.
- Dummy dependency configuration and a common-image Compose blueprint are available for review.
- Applied architectural choices appear in ADL.
- Documentation and local runtime checks are recorded separately from deployment acceptance.
