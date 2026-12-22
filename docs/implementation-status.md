# Relay delivery log
Phase 0 completed. Baseline 54 tests passed and one opt-in gVisor test skipped. Preserve SQLAlchemy leases, sessions, MCP identity binding and worker approvals. See current-architecture.md for the defect analysis.

1. Retain lease states and project model/tool waits in checkpoint metadata. Control endpoint, OTel boundaries and clarification implemented. 37 core tests passed.

2. Share canonical discovery and revalidate before dispatch. 27 tests passed, 1 skipped. Nexus reader through stdio returned four hits and extracted 3008 characters.

3. Scope memory and compressed context to the run and tenant. 41 tests passed. Semantic vector indexing remains pending.

4. Use dependency checks and stable priority ordering with a fenced lease per worker. 21 runtime and harness tests passed including timeouts, circuit restrictions on fallback and cycle rejection. In-flight blocking I/O can only stop at its next boundary.

5. Persist validated artifact bytes and digest in additive migration 0003. Expire approvals on resolution and during periodic cleanup. 37 tests passed for workspace and runtime. No sandbox backend was enabled on the host.

6. Select trusted versioned skills only when their required tools are authorized. Evidence IDs, deduplication, bounded correction and artifact confirmation checks added. 71 passed, 1 skipped. Semantic fact verification and general contradiction detection remain open.

7. Keep the existing React workspace and project the runtime into its timeline and conversation. TypeScript and Vite build passed. Two Chrome flows passed on a disposable API and worker after correcting a name collision in source metadata.

8. Use isolated SQL and browser fixtures, a controlled PostgreSQL cluster and an explicit optional archive export. SQLite round trip and migration of the existing 67 runs passed. PostgreSQL passed with two workers. 79 pytest cases passed, zero failed, one live runner skipped. Two browser flows, build, type checks, lint and dependency checks passed. 120 measured demo trajectories matched.

## Current handoff

Phase 8 local verification is recorded in [verification-report.md](verification-report.md). Production readiness remains open. Current schema head is 0003_files. Relay on port 18776 and Nexus on 18777 passed health checks. The local backup is work/relay-before-files-1797381871.db outside the source distribution. Keep it private. See [startup commands](deployment.md).

## Next implementation steps in order

1. Reproduce the primary-host miss with a controlled public test collection in Nexus. Add domain-aware retrieval and ranking at the search provider boundary. Take only available published dates. Repeat the three-company test without supplied URLs and assess each attributed claim against its passage. Compare with [recorded behavior](verification-report.md).
2. Extend the run state to persist immutable revision history and task-specific success assertions. Add cancellation tests during blocking provider calls and a cold restart test that spans separate worker processes. Preserve approval fingerprints and deny replay of uncertain writes.
3. Provision a disposable Linux gVisor runner and run the skipped test from [testing](testing.md). Exercise adversarial filesystem, CPU, timeout, process and networking cases there before enabling sandbox tools.
4. Validate S3 and Composio using isolated operator-provided test credentials. Verify revocation, retention and recovery. Add distributed traces, independent quota reconciliation and production deployment tests.
5. Add semantic retrieval with tenant filters and deletion tests, optional team roles, and provider-native message adapters. All require new integration and migration checks.

The supplied adapter does not implement general semantic contradiction detection. Searches can require supervised source selection. The timeline shows event metadata and confirmed results. Full internal model deliberation and credentials are excluded. The graph index was stale for edited paths. Verification relied on direct source reads and executable tests.
