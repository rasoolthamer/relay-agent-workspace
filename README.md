# Relay

Relay is a personal AI agent workspace with a durable worker, scoped tools, persistent memories, and user approvals. The default deterministic adapter uses a fictional inbox and never sends email.

## Agent harness

[Architecture](docs/architecture.md) · [API](docs/api.md) · [Runtime](docs/agent-loop.md) · [Setup](docs/deployment.md) · [Test commands](docs/testing.md) · [Verified scope](docs/verification-report.md) · [Troubleshooting](docs/troubleshooting.md)

Use the controls beside a turn to pause, resume, answer a question, stop or branch a safe checkpoint. Run activity shows prerequisites, tasks, discovered tools and expandable events. The Memory checkbox controls recall for the next turn. Download files from the response or Artifacts. Include a title suffix such as .docx, .pdf or .pptx when asking for a document. Use CSV source text for .xlsx. Rendered downloads are immutable. Legacy entries remain available as plain text.

The default demo adapter supports the sample workflows. Configure a compatible model for general conversations and new file-generation requests. A separately registered Nexus bridge adds search and extraction. See [tool management](docs/tool-management.md). Check the [status log](docs/implementation-status.md) before deploying.

## Model picker

In compatible mode, open the model button next to the composer. **Free options** shows free routes, free quotas, trials and installed models. **Available** limits the list to configured routes. Combine both filters to hide paid entries and missing keys. Availability is a configuration check. The provider can still reject a request for capacity, eligibility or quota reasons.

* **Local** uses installed Ollama models on the Relay host at 127.0.0.1:11434 when `RELAY_LOCAL_OLLAMA=1`. Relay does not download models. External tools can still make network requests.
* **Free** includes anonymous Kilo routes and services such as OpenRouter or Z.AI that need their own key. Use non-sensitive test prompts with public routes. Selected providers receive the task, recent turns, matching memories and tool observations. A router may forward them to another host.
* **Free quota** depends on the provider account, model and plan. Check billing before using an account with paid access. **Trial credit** can expire. **Check price** means Relay could not confirm a free tier. The Limits panel tracks this workspace's usage and cannot read the provider's balance.

Store only the required provider credentials from `.env.example` in the server environment. Restart both API and worker after changes. Server keys are shared by accounts on this installation. Chat selection never changes to a paid model on failure. The service refreshes discoverable lists after five minutes and local models after twenty seconds. Other providers use curated lists. Use `GET /api/model-catalog` for grouped metadata and `GET /api/models` for selectable IDs. Both endpoints require a session.

On this Windows installation with the existing sibling `work` directory, start `.\Run-Local.ps1 api` and `.\Run-Local.ps1 worker` in separate terminals. These use the existing local database, port 18776 and model settings in `.env`. For a fresh installation follow the setup below.

## Run it

Use Docker Compose v2.24+ or run Python 3.13 and Node 22.12+ locally. For a new Compose installation, copy .env.example to .env and set a unique URL-safe POSTGRES_PASSWORD before startup. For an existing volume preserve the configured password until it is rotated in PostgreSQL.

```sh
docker compose up --build
```

Open [http://localhost:8000](http://localhost:8000) and create a workspace with a password of at least 12 characters. Compose starts PostgreSQL, applies the migration, and launches the API and worker.

For local development, use three terminals. Run both Python processes with the same environment variables and working directory.

```powershell
cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m alembic upgrade head
.venv\Scripts\python -m uvicorn relay.api:app --no-access-log
```

```powershell
cd backend
.venv\Scripts\python -m relay.worker
```

```powershell
cd frontend
npm ci
npm run dev
```

Open [http://localhost:5173](http://localhost:5173) for hot reload. The local database defaults to `backend/relay.db`. On Unix use `.venv/bin/python`. Run `npm run build` to serve the compiled workspace directly from FastAPI after restarting the API.

Existing deployments can find the migration, MCP registry, and separately deployed sandbox broker in the [operations guide](OPERATIONS.md).

## Try the workflows

1. Submit **Save inbox digest**. Watch discovery and execution for two tools, then open the resulting text in Artifacts.
2. Submit **Remember: I prefer short meeting notes.** or save it in Memory. Submit **Recall preferences about meeting notes** in a new run.
3. Submit **Simulate sending: Thanks for the update.** Open Approvals and inspect the exact parameters. Approve to create a fictional outbox artifact.
4. Create a recurring schedule for **Save inbox digest** with `* * * * *` and select the sample inbox and text artifact tools. Close the browser, wait for the next minute, and reopen Runs.
5. Submit **Test tool failure** and inspect the failed state in Runs. Check your workspace from a second signed-in account to verify isolation.

## Enable live integrations

1. Copy `.env.example` to `.env` for Compose. On a direct launch, export settings to both API and worker environments. Set `RELAY_MODEL_MODE=compatible`, `RELAY_MODEL_API_KEY`, and a model with Chat Completions JSON mode. Set pricing to match the model for estimated budget accounting.
2. Set `COMPOSIO_API_KEY` to the Platform project key. Configure auth configs for the desired apps and set the corresponding `COMPOSIO_AUTH_*` environment variables.
3. Put the service behind HTTPS. Configure the Composio project's callback identity verifier to `https://your-relay-host/api/oauth/verify`. Set `RELAY_SECURE_COOKIE=1` and `COMPOSIO_VERIFIED_OAUTH=1`. Use a project whose OAuth verifier is configured for this deployment.
4. Sign in to Relay on that HTTPS origin, open Connected apps, and complete a connection. Start with a read-only task such as **Summarize my latest calendar events**. Live calls require a valid matching connection and are checked again at dispatch.
5. Keep keys in deployment secrets. Use a URL-safe database password with the sample Compose URL, or provision the database and inject a correctly encoded `DATABASE_URL`. Enable reverse-proxy request-size and concurrency limits, TLS, and database backup before exposing the service to users. Run migrations as a separate deployment job.

The live interface uses the [Composio v3.1 Tools API](https://docs.composio.dev/reference/api-reference/tools) and [Connected Accounts API](https://docs.composio.dev/reference/api-reference/connected-accounts). The model adapter uses [Chat Completions JSON mode](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create). Provider credentials and OAuth callbacks are required to complete live verification.

## Event triggers

Authenticated clients create subscriptions with `POST /api/triggers` using `topic`, `prompt`, and an explicit tool `scope`. Session-authenticated mutation requests require `X-Relay-Request: 1`. A trusted event publisher posts JSON with string fields `owner`, `topic`, and `id` to `POST /api/events/ingest`. Send Unix seconds in `X-Relay-Timestamp` and a lowercase hexadecimal HMAC-SHA256 of `timestamp + "." + raw body` in `X-Relay-Signature`. Event IDs deduplicate by workspace and topic. Provider payload content is excluded from model context.

## Verify

```sh
cd backend
python -m pytest
```

```sh
cd frontend
npm ci
npm run build
```

The test suite uses migrated temporary SQLite files, stdio and in-process Streamable HTTP MCP servers, and an explicit mock transport for Composio contract tests. The live sandbox integration test is opt-in on a Linux Docker/gVisor runner. `evals/cases.jsonl` lists deterministic examples and additional security scenarios. See [ARCHITECTURE.md](ARCHITECTURE.md) for implementation and rollout boundaries.

