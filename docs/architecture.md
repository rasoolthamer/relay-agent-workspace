# Relay component boundaries

One authenticated user owns a workspace. The API persists requests. Workers select model adapters, check permissions, build context, and persist progress. Tools cannot authorize their own execution.

```mermaid
flowchart LR
 UI[React chat] -->|HTTP| API[FastAPI]
 API -->|owner checks| DB[(SQL)]
 DB -->|snapshot + events| API
 API -->|SSE| UI
 DB -->|lease| W[Worker]
 W --> C[Context + skills]
 C --> M[Model gateway]
 M -->|Decision| W
 W --> P[Plan and authorization]
 P -->|approval intent| DB
 P --> T[ToolRouter]
 T --> N[Nexus via MCP]
 T --> A[Native and Composio]
 T --> B[Isolated broker]
 W --> V[Evidence and file verification]
 V --> DB
```

The worker is the composition root. An installation can restrict its behavior with RELAY_AGENT_PROFILE, model configuration, budget limits and MCP registrations. Use one consistent policy per queue. The profile narrows the workspace catalog. It cannot grant a missing capability. Example environment value for a research-only worker

```json
{"name":"Reader","instructions":"Prioritize primary sources.","tools":["mcp.nexus.web_search","mcp.nexus.web_extract","workspace.observation"],"skills":["deep-research","academic"],"read_only":true,"memory":false,"token_limit":24000,"delegation":false}
```

Other optional fields include models (allowed identifiers) and parallel. Worker-side refusal applies even if a shared UI still displays more options. See [decision record](architecture-decisions.md), [migration](migration-plan.md), and [verification](verification-report.md).
