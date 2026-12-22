# Relay harness operations

## Upgrade an existing deployment

Install the updated backend dependencies and apply `python -m alembic upgrade head` from `backend` before starting the web process and workers. Revision `0002_observations` adds the run observation table. Revision `0003_files` stores validated files and indexes expiring approvals. Drain workers and back up data before upgrading. Existing checkpoints remain readable. Keep the same workspace database and authentication configuration.

## Budgeting and recovery

Set `RELAY_CONTEXT_LIMIT` to bound model context, and `RELAY_MAX_TOKENS`, `RELAY_MAX_RUN_COST`, and `RELAY_COST_PER_MILLION_TOKENS` to bound run spend. The compatible adapter reserves a conservative UTF-8 byte estimate for input and sets an output limit before dispatch. Relay settles against returned usage or holds the reservation when usage is unavailable. Cost estimates depend on the configured price and provider accounting.

Large tool results are stored as workspace- and run-owned observations. Models receive a preview and can request a page with `workspace.observation`. Authenticated clients can read pages at `GET /api/runs/{run}/observations/{id}?offset=0`. Follow-up turns and low-ranked memory are dropped first when context fills.

A plan can batch two or three independent reads. A failure can lead to an updated plan that preserves completed steps. Each confirmed branch checkpoints independently. Reclaiming an expired lease can retry unfinished reads. Interrupted subagent model calls retain their token reservations and surface a failure for replanning. They are not silently replayed. The worker continues to mark potentially delivered external writes as uncertain.

## Register MCP servers

Set `RELAY_MCP_SERVERS` in the server and worker environment to a JSON array. Registration is an operator action. Use the workspace UUID from authenticated `GET /api/me`. A registration exposes only its listed aliases. An alias is approval-gated unless you explicitly set `read_only` for a tool you have verified has no side effects. For credentialed servers, use a distinct `RELAY_MCP_SECRET_*` variable per workspace and keep its value in the deployment secret store.

```json
[
  {
    "name": "catalog",
    "owner": "11111111-1111-1111-1111-111111111111",
    "transport": "http",
    "endpoint": "https://mcp.example.com/mcp",
    "bearer_env": "RELAY_MCP_SECRET_CATALOG_WORKSPACE1",
    "tools": {
      "lookup": {
        "name": "lookup_public_item",
        "description": "Look up an item by name in the catalog",
        "read_only": true
      }
    }
  }
]
```

Streamable HTTP supports public HTTPS endpoints on port 443 with optional bearer authentication. Relay pins a validated public DNS address and keeps the original TLS identity. Configure worker egress policy as a second boundary. The client initializes and closes an MCP session for each discovery or execution and rechecks the schema and registration before dispatch. OAuth discovery and token refresh are outside this registration flow.

For stdio, set `transport` to `stdio`, omit `endpoint` and `bearer_env`, specify an absolute `command` and an optional `args` array, and map child environment names to secret references through `env`. Run only operator-trusted stdio server executables. They are local child processes and inherit the MCP SDK's platform environment defaults in addition to the explicitly mapped variables. They share the worker's OS trust boundary. User prompts cannot register servers, supply a transport URL, or launch a stdio executable.

Restart the API and workers after editing the registry. An authenticated workspace can list its registered names through `GET /api/mcp/tools`. Large binary MCP payloads are outside the enabled result types. MCP tools are available for manual runs. Read-only MCP tools can also be delegated within a manual run.

## Deploy the isolated sandbox broker

The broker runs separately on a dedicated Linux runner with Docker Engine and the gVisor `runsc` runtime configured. Keep its Docker socket and runner credentials away from the Relay API and worker. Use a dedicated engine with no other application workloads. Build the image from the repository root with `docker build -t relay-sandbox:local sandbox`. Provision the image on the runner, then use the immutable image ID returned by `docker image inspect --format '{{.Id}}' relay-sandbox:local` or a registry digest.

On the runner, install the backend requirements. Set `RELAY_SANDBOX_DOCKER` to the absolute Docker executable, `RELAY_SANDBOX_IMAGE` to the image ID or digest, and `RELAY_SANDBOX_TOKEN` to a random secret of at least 32 characters. Start the broker from `backend`:

```sh
python -m uvicorn relay.sandbox:create_broker --factory --host 127.0.0.1 --port 9010 --no-access-log
```

Configure the worker with `RELAY_SANDBOX_URL` and the same secret. The address can use literal loopback HTTP on the same trusted runner or HTTPS for a separate host. Use a TLS reverse proxy for a remote worker and restrict inbound access. The application Compose stack deliberately has no Docker socket or embedded broker.

Each job gets a disposable non-root container, a read-only image, a 32 MiB tmpfs, a private network namespace with networking disabled, 0.5 CPU, 128 MiB memory, and a 24-process limit. A six-second child command limit and a host-side container deadline bound execution. The broker permits two concurrent jobs per process. The broker checks the daemon for gVisor and enforceable CPU, memory, swap, and PID limits. Missing capabilities or a missing pinned image fails the job before the code runs.

A job can write up to three UTF-8 files under `/work/artifacts`. Approved file types here are text contents, with names and size validated by the runner. Confirmed outputs become normal run artifacts. The isolated workspace is discarded after execution. For a machine with the required runner, set `RELAY_TEST_SANDBOX=1` and run `python -m pytest tests/test_mcp_sandbox.py -q`.

Official references for deployment and transport behavior. [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x) · [Docker container isolation flags](https://docs.docker.com/reference/cli/docker/container/run/) · [gVisor installation](https://gvisor.dev/docs/user_guide/install/)

