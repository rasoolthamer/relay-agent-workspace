# Relay architecture

## Application boundary

FastAPI serves a React workspace and a private JSON API. The worker is a separate process that uses the same database. PostgreSQL provides transactional claims and row locks in deployment. SQLite uses WAL and immediate writes for local development. This keeps the durable run, lease, audit event, approval, and artifact transitions in one transaction domain.

## Execution and recovery

```mermaid
flowchart LR
    Browser --> API
    API --> DB[(Database)]
    Scheduler --> DB
    Webhook --> API
    DB --> Worker
    Worker --> Context --> Model
    Model --> Policy --> Tool
    Policy --> Approval --> DB
    Tool --> DB
    DB --> API
    API --> Activity[Run activity stream]
```

The application enqueues manual, scheduled, or signed-event work. The worker acquires a bounded lease, assembles a limited context, and asks for one structured decision at a time. Available tools are a small server allowlist. The model first selects a relevant name. The router then loads that tool's schema and version and validates arguments before dispatch. The checkpoint holds bounded observation previews, pointers to larger run-owned observations, the current schema, budget counters, pending parallel work, and any pending approval. A structured plan can require dependencies between tool calls. Completion requires confirmed outcomes for all steps in the current plan. The worker dispatches independent read-only branches concurrently and records each completed branch. Adaptive revisions preserve completed steps. Subagents receive a role, objective, explicit read-only tool scope, their own bounded context, and budget from the parent reservation. Their structured results return to the parent plan.

A worker that loses its lease cannot commit a result. Local artifact writes and their outcomes commit together. Read operations can retry after transient network errors or worker loss. A sensitive provider write records the start before dispatch. If interrupted, the run reports uncertain delivery and requires verification in the provider. Approval cannot be replayed across actions. Activity streams report persisted events and final output, and usage reports estimated model cost. Background runs require a stored tool scope and exclude outbound communications.

## Data model

One account owns one workspace. `users` has ownership foreign keys to sessions, runs, memories, connections, schedules, triggers, artifacts, approvals, run events, and observations. Artifacts, approvals, observations, and events also reference the originating run. A recurring schedule stores the next UTC occurrence. Run ownership and request key are unique together. Events deduplicate on the delivery ID and topic within the signed publisher's workspace. A missed cron interval coalesces to one run. A one-time schedule disables after dispatch. Notifications are derived from recent run state in the application.

## Memory and context

In-flight state is working memory. Each run and its events retain its prompt and outcome. A selected completed run can be the starting point for a follow-up. Its same-owner ancestry contributes up to twelve bounded turns. Persistent memory is explicitly saved through the Memory view or a manual `Remember:` request. A record is semantic, episodic, or procedural with source, optional expiration, and tenant ownership. Persistence normalizes whitespace and deduplicates case-insensitively by type. Retrieval ranks a bounded recent candidate set by token overlap and recency, and supplies at most five short excerpts. Users can remove individual entries and export or delete workspace data. Expiring memories stop participating at their expiration time. The worker periodically removes expired memories and sessions and prunes old rate-limit counters. Provider replies enter model context as untrusted data with bounded previews. The compatible model path reserves estimated input and output capacity before dispatch and settles with provider usage. Runs can page through offloaded results using a workspace- and run-scoped identifier.

## Trust boundaries

Browser sessions are random opaque credentials stored as hashes. Passwords are Argon2id hashes. Application queries enforce owner scope; provider calls check an explicit private connected account owned by the workspace. Only opaque account identifiers are persisted locally. The Composio callback confirms the same signed-in app identity before recording a connection. Only the operator can register tool endpoints. Nexus extraction accepts public URL arguments through its own policy. Tool arguments are schema-validated. Remote schema references are rejected. The configured LLM endpoint is an operator trust boundary whose server receives task context.

A sensitive action pauses until a user reviews the account and exact arguments. The server verifies a canonical fingerprint, marks the approval consumed, and never automatically repeats a potentially delivered external write. The application uses same-origin browser requests and fixed-window database rate limits. A deployment webhook secret authorizes event publishers to match existing workspace triggers. Treat that secret as a privileged publisher credential.

## Implementation decisions and coverage

The initial product uses a custom persisted state machine and SQLAlchemy with Alembic instead of adding a second framework checkpoint store and a separate Redis queue. React/Vite is served from the API image, so browser auth and SSE share one origin. Composio v3.1 direct tool calls keep exact tool-version and account selection at the application's approval boundary.

Each account owns an isolated workspace. Files have text previews and validated payloads. Model streaming publishes provisional answer text. Optional fallback is limited to configured same-provider zero-price targets. Worker hooks support OpenTelemetry instrumentation. PostgreSQL has a two-worker smoke test. Production remains unverified.

See the [component map](docs/architecture.md), [execution model](docs/execution-engine.md), [security notes](docs/security.md) and [verification report](docs/verification-report.md).
