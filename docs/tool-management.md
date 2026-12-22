# Tool lifecycle

ToolRouter builds a workspace catalog from native adapters, operator MCP registration and application integrations. The worker intersects it with schedule or trigger scope and optional profile. Connection checks can still fail for a listed app. Only the operator registers endpoints. See [operations](../OPERATIONS.md) for transport configuration.

A provider submits one JSON Decision. Batch holds two or three independent calls. Canonicalization resolves an exact name first. Aliases include web_search, search_web, web.extract, web.open, web.map, web.research and web.retrieve. Nexus names map to registered search, extraction, site map, research and status operations. Native web.search uses RSS. There is no independent Nexus find or rerank endpoint.

The shared discovery helper checks the current catalog and obtains a validated live definition. A matching fingerprint indicates an unchanged schema. Discovery metadata is bounded and scoped to a checkpoint. A cache entry grants no permissions. Serial rejection feedback can correct a malformed invocation. Parallel and child paths have additional read-only restrictions. Remote errors should never be retried as if a write were a read. See [baseline](current-architecture.md) for the observed incident.

Nexus evidence keeps URLs, source IDs, titles, hosts, available dates, retrieval time, invocation provenance and excerpts. URL identity strips tracking parameters. The review scores lexical overlap, selects verbatim windows, flags coverage gaps and conflicting numeric labels. These are prompts for follow-up. Citation checks validate the referenced IDs. Attributed claims remain untrusted. Neither a search hit nor an ID match proves factual accuracy.
