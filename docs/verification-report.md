# Relay verification report

Local engineering verification on 16 December 2026. No production release. Scope is the existing single-owner platform. The local app and worker were restarted against the preserved database. The localhost health check returned ok, the UI returned HTTP 200, anonymous metrics returned 401 and Nexus health returned 200. See [startup commands](deployment.md) and [exact test commands](testing.md).

## Results

| Area | Status | Evidence and limits |
|---|---|---|
| API, sessions, chat and worker | VERIFIED | Real local API, React, authentication and synthetic runs. Local SQLite upgraded with 67 existing records retained. |
| Runtime, transitions and recovery | VERIFIED | Lease reclaim, interruption fencing, clarification, pause, resume, safe branching, timeout, retry and cancellation tests. No arbitrary historical rollback. |
| Agent loop and decisions | VERIFIED | Iterative decisions, schema validation, role and budget boundaries, early plan completion rejection. Decisions use JSON and support explicit batches. |
| Gateway and providers | PARTIALLY IMPLEMENTED | Configured default and local Ollama both produced a streamed finish decision containing the correct arithmetic result. The default used 633 reported tokens, the local check 167. Ollama originally returned a malformed decision. JSON-schema output fixed the tested case. No comprehensive provider certification or cost reconciliation. |
| Tool discovery incident | VERIFIED | Repeated searches across a lease change, schema correction, direct follow-up discovery, isolated child calls, unauthorized requests and parallel reads covered. Exact historical failing name was unavailable. See [audit](current-architecture.md). |
| MCP | VERIFIED | Local stdio and controlled Streamable HTTP transport tests, private DNS rejection, TLS pinning tests, bearer contract and write gate. Actual Nexus reader accessed through stdio. Third-party MCP availability varies. |
| Composio and Gmail | IMPLEMENTED BUT NOT LIVE-VERIFIED | Controlled contract and approval tests only. Requires project credentials, authorized connected account and appropriate OAuth scopes. No real inbox or sending test in this change. |
| Context and memory | PARTIALLY IMPLEMENTED | Recall, owner isolation, bounded context, compaction, opt-out, explicit saves, editing and offloading. No vector retrieval or background consolidation. |
| Planning and parallelism | VERIFIED | Typed DAG, cycle rejection, priority ordering, adaptive replanning, per-item persistence, read fan-out and budgets. The scheduler checks model proposals. It does not optimize arbitrary graphs. |
| Delegation and middleware | PARTIALLY IMPLEMENTED | Isolated roles, scoped tools, concurrency, reservation and interruption tests. Hooks expose immutable metadata. No durable multi-host child message bus. |
| Skills | PARTIALLY IMPLEMENTED | Seven operator manifests. Dependency filtering and representative outputs tested. No third-party package lifecycle. Coding and data-analysis skills need live sandbox verification. |
| Research and verification | PARTIALLY IMPLEMENTED | Repeated live retrieval, passage selection, source IDs, bounded correction, gap and numeric conflict hints. See experiment below. |
| Approval and isolation | VERIFIED | Synthetic approvals, exact action binding, expiry, tampering, repeated decision denial, account scoping, private artifact checks and ambiguous delivery protection. These are bounded tests, not an independent security audit. |
| Live gVisor execution | BLOCKED | Linux runner with Docker, runsc and pinned offline image unavailable. Broker authentication, limits configuration and mocked output handling passed. |
| Files and previews | VERIFIED | Tests generated and reopened PPTX, DOCX, PDF and XLSX. CSV formula mitigation, PNG validation, JSON rejection, checksum failure and owner denial covered. Text/code exports are downloads. No visual fidelity or factual content guarantee. |
| Optional S3 archive | IMPLEMENTED BUT NOT LIVE-VERIFIED | AWS SDK stub tested conditional upload and byte verification. Requires bucket, trusted endpoint and credentials. SQL remains authoritative. |
| UI | VERIFIED | TypeScript and Vite build plus two Chrome flows against an isolated API. Registration, recall checkbox, pause/resume, SSE progress, artifact download, expanded activity, follow-up, fork, cancellation and 390px viewport. |
| Database | VERIFIED | SQLite upgrade, downgrade to 0002 and re-upgrade on disposable data. PostgreSQL 17 migration, separate API, two workers, scheduled task and cross-account denial on a disposable cluster. |
| Monitoring and evaluation | PARTIALLY IMPLEMENTED | Owner metrics, activity snapshots, tracing hooks and 120 measured trajectories. No configured distributed collector, service-level alerts or production load test. |
| Docker development | IMPLEMENTED BUT NOT LIVE-VERIFIED | Compose and Dockerfile supplied. This host did not run the Docker build. |
| Shared-team RBAC, full historical replay, semantic entailment, native non-compatible gateways | NOT IMPLEMENTED | Additional designs and tests required before claiming these capabilities. |

## Test totals

Baseline had 54 passes and one skip. Final pytest had **79 passed, 0 failed, 1 skipped**. The skip is the live Linux isolation test. Starlette issued one TestClient dependency deprecation warning. Ruff passed and mypy reported no errors across 22 modules with missing imports ignored. The Python codebase is not fully annotated. Pip check passed. Frontend had two successful browser flows and no reported page errors. The benchmark had 120 matches and zero mismatches. See [benchmarks](benchmarks.md).

## Research experiment

A disposable account and controlled action sequence exercised the real Nexus reader with two distinct Python documentation searches and extraction in one worker run. Three actions completed and eight deduplicated sources were recorded. This verifies the retrieval path independently of model planning.

In the three-company reasoning comparison, parallel searches returned academic and aggregator links without the three primary hosts. The first two attempts stopped at that gate. For the guided test, primary URLs were explicitly supplied to the extraction stage. A successful transport with an empty passage initially counted as success. Extraction now requires usable text and an HTTP(S) source, with regression tests for missing, blank and empty passages. The final guided run recorded six successful actions, fifteen evidence records, three extracted primary hosts and three attributed sources in a local Ollama answer. The plan and source selection were controlled by the test. Autonomous primary-source discovery, publication recency, benchmark interpretation and claim-level entailment were not established.

## Acceptance and remaining risks

Scenarios 1, 2, 4 and 6–12 have representative checks. Model and worker tests are separate where indicated. Memory retrieval persists through SQL and separate requests. A full cold restart with a live model recalling a new preference was not independently measured. The combined report and slides test used scripted model actions with real renderers. No external messages, cloud deployments or purchases were made.

Before production, test isolation on a disposable Linux host, configure vault-backed credentials and rotate exposed secrets, verify external accounts with test identities, restore backups in a separate environment, exercise prolonged concurrency and rollback, instrument failures and provider costs, and review admission, storage, retention, cross-tenant and egress controls. See [next steps](implementation-status.md).
