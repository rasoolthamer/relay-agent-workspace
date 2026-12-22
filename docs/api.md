# API guide

Use /docs on a private development instance for generated request schemas. The browser stores the session cookie after POST /api/auth/register or /api/auth/login with email and password. Send X-Relay-Request with value 1 on mutations. POST /api/auth/logout ends the session. GET /api/health is public. The routes below require a session.

| Method and path | Purpose |
|---|---|
| GET /api/model-catalog, /api/models, /api/usage?model=ID | Provider metadata and workspace usage |
| GET /api/chats, /api/chats/{id} | Conversation tips and owner history |
| POST /api/runs | Send prompt, model, optional parent_id, use_memory. Optional Idempotency-Key header |
| GET /api/runs/{id} | Run, runtime phase, tasks, skills, artifacts and events |
| GET /api/runs/{id}/stream | SSE snapshots with revision IDs and keepalives. Reconnect obtains latest state |
| POST /api/runs/{id}/control | operation pause, resume, fork or retry. Include answer when waiting_user |
| POST /api/runs/{id}/cancel | Fence pending work, unless an outside write is in flight |
| GET /api/approvals and POST /api/approvals/{id} | Review operation, submit approve boolean |
| GET or POST /api/memories | Read or create text, kind and optional days |
| PUT or DELETE /api/memories/{id} | Replace or delete an owned entry |
| GET /api/artifacts, /api/artifacts/{id}/download | Preview text, metadata, verified file attachment |
| GET /api/runs/{id}/observations/{observation_id}?offset=0 | Owner-scoped raw page for that run |
| GET /api/mcp/tools, /api/apps, /api/background-tools | Registered integrations and scopes |
| GET /api/metrics | Owner state and event counts, totals for latest 100 runs |
| GET /api/export | Workspace JSON including artifact text. Download binary files separately |

Post a new turn with a fresh idempotency key and the prior terminal run as parent. The worker controls effects. A 202 response confirms enqueue only. 401 means login required, 404 covers unknown or foreign resources, 409 an invalid transition or stale approval, 422 an invalid request and 429 a rate limit. See README for schedules and signed events.
