import asyncio
import os
import socket
import sys
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from test_workspace import account, get, submit

from relay import mcp_client
from relay.mcp_client import MCPClientManager, MCPError, Registration
from relay.model import Decision
from relay.sandbox import Job, SandboxError, SandboxRunner, container_command, create_broker
from relay.tools import ToolRouter
from relay.worker import Worker


def config(owner, **settings):
    return {
        "name": "fixture",
        "owner": owner,
        "transport": "http",
        "endpoint": "https://fixture.example/mcp",
        "tools": {"add": {"name": "add", "description": "Add two numbers", "read_only": True}},
        **settings,
    }


def test_stdio_round_trip(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(
        "from mcp.server.fastmcp import FastMCP\n"
        "server = FastMCP('fixture')\n"
        "@server.tool()\n"
        "def add(a: int, b: int) -> int:\n    return a+b\n"
        "server.run(transport='stdio')\n",
        encoding="utf-8",
    )
    owner = str(uuid4())
    manager = MCPClientManager(
        [config(owner, transport="stdio", endpoint=None, command=sys.executable, args=[str(script)])]
    )
    tool = "mcp.fixture.add"
    definition = manager.perform(owner, tool)
    assert definition["schema"]["type"] == "object"
    assert manager.perform(owner, tool, {"arguments": {"a": 2, "b": 5}, "version": definition["version"]})[
        "structured_content"
    ] == {"result": 7}
    manager.unregister(owner, "fixture")
    with pytest.raises(MCPError, match="workspace policy"):
        manager.perform(owner, tool)


def test_streamable_http_round_trip_with_bearer(monkeypatch):
    owner = str(uuid4())
    monkeypatch.setenv("RELAY_MCP_SECRET_TEST_HTTP", "fixture-only")
    manager = MCPClientManager([config(owner, bearer_env="RELAY_MCP_SECRET_TEST_HTTP")])
    server = FastMCP(
        "test server",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @server.tool()
    def add(a: int, b: int) -> int:
        return a + b

    app = server.streamable_http_app()
    methods = []

    async def require_bearer(scope, receive, send):
        assert dict(scope["headers"])[b"authorization"] == b"Bearer fixture-only"
        methods.append(scope["method"])
        await app(scope, receive, send)

    async def fake_resolve(host):
        assert host == "fixture.example"
        return "8.8.8.8"

    monkeypatch.setattr(mcp_client, "resolve_public", fake_resolve)
    monkeypatch.setattr(mcp_client, "PinnedTransport", lambda *_: httpx.ASGITransport(app=require_bearer))

    async def smoke():
        async with app.router.lifespan_context(app):
            definition = await manager.operation(owner, "mcp.fixture.add")
            result = await manager.operation(
                owner,
                "mcp.fixture.add",
                {
                    "version": definition["version"],
                    "arguments": {"a": 20, "b": 22},
                },
            )
            assert result["structured_content"] == {"result": 42}

    asyncio.run(smoke())
    assert methods.count("POST") >= 5


def test_mcp_rejects_private_dns_and_cross_workspace_configuration(monkeypatch):
    owner = str(uuid4())
    other = str(uuid4())
    secret = "RELAY_MCP_SECRET_TEST_HTTP"
    manager = MCPClientManager([config(owner, bearer_env=secret)])
    assert manager.catalog(other) == {}
    with pytest.raises(ValueError, match="exclusive"):
        manager.register(Registration.model_validate(config(other, bearer_env=secret)))

    def fake_lookup(*args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_lookup)
    with pytest.raises(MCPError, match="public"):
        asyncio.run(mcp_client.resolve_public("fixture.example"))
    with pytest.raises(ValueError):
        Registration.model_validate(config(owner, endpoint="http://fixture.example/mcp"))


def test_generic_mcp_write_pauses_before_dispatch(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    owner = client.get("/api/me").json()["id"]
    settings = config(owner, tools={"add": {"name": "add", "description": "Update a fixture record"}})
    router = ToolRouter(engine, mcp=MCPClientManager([settings]))
    calls = []
    tool = "mcp.fixture.add"

    def perform(workspace_id, name, action=None):
        assert workspace_id == owner and name == tool
        if action:
            calls.append(action)
            return {"updated": True}
        return {"version": "fixture-version", "schema": {"type": "object", "additionalProperties": False}}

    monkeypatch.setattr(router.mcp, "perform", perform)
    with pytest.raises(MCPError):
        router.mcp.lookup(str(uuid4()), tool)

    class Model:
        def decide(self, context):
            if context["steps"]:
                return Decision(kind="finish", answer="Fixture updated"), 0
            if not context["selected"]:
                return Decision(kind="discover", tool=tool), 0
            return Decision(kind="call", tool=tool), 0

    run_id = submit(client, "Update my fixture record")
    worker = Worker(engine, model=Model(), router=router)
    worker.tick()
    assert not calls and get(client, run_id)["run"]["state"] == "waiting_approval"
    approval = client.get("/api/approvals").json()[0]
    assert client.post("/api/approvals/" + approval["id"], json={"approve": True}).status_code == 200
    worker.tick()
    assert len(calls) == 1 and get(client, run_id)["run"]["state"] == "completed"


def test_sandbox_broker_auth_and_hardened_configuration():
    class Runner:
        def run(self, job):
            assert job.language == "shell"
            return {"exit_code": 0, "stdout": "ok", "stderr": "", "files": []}

    token = "fixture-only-bearer-for-the-broker"
    client = TestClient(create_broker(Runner(), token))
    payload = {"language": "shell", "code": "printf ok"}
    assert client.post("/execute", json=payload).status_code == 401
    assert (
        client.post(
            "/execute", json=payload | {"mount": "/"}, headers={"Authorization": "Bearer " + token}
        ).status_code
        == 422
    )
    response = client.post("/execute", json=payload, headers={"Authorization": "Bearer " + token})
    assert response.json()["stdout"] == "ok"
    flags = container_command("docker", "job", "sandbox@sha256:" + "a" * 64)
    for flag in (
        "--network=none",
        "--runtime=runsc",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--memory=128m",
        "--memory-swap=128m",
        "--pids-limit=24",
        "--cpus=0.5",
        "--pull=never",
    ):
        assert flag in flags
    assert not any(flag in flags for flag in ("-v", "--mount", "--privileged", "-e"))


def test_sandbox_result_creates_run_owned_artifact(workspace, monkeypatch):
    engine, app = workspace
    owner, other = account(app), account(app, "other@example.test")
    monkeypatch.setenv("RELAY_SANDBOX_URL", "http://127.0.0.1:9010")
    monkeypatch.setenv("RELAY_SANDBOX_TOKEN", "fixture-only")
    monkeypatch.setattr(
        "relay.tools.execute_sandbox",
        lambda _: {
            "exit_code": 0,
            "stdout": "finished",
            "stderr": "",
            "files": [{"title": "output.txt", "text": "isolated"}],
        },
    )

    class Model:
        def decide(self, context):
            if context["steps"]:
                return Decision(kind="finish", answer="Artifact saved"), 0
            if not context["selected"]:
                return Decision(kind="discover", tool="sandbox.run"), 0
            return Decision(
                kind="call", tool="sandbox.run", arguments={"language": "python", "code": "print(1)"}
            ), 0

    run = submit(owner, "Compute one and write the result")
    Worker(engine, model=Model()).tick()
    assert get(owner, run)["run"]["state"] == "completed"
    assert owner.get("/api/artifacts").json()[0]["text"] == "isolated"
    assert other.get("/api/artifacts").json() == []


@pytest.mark.skipif(
    not os.getenv("RELAY_TEST_SANDBOX"), reason="requires a disposable Linux Docker/gVisor runner"
)
def test_live_sandbox_files_network_limits_and_workspace_reset():
    runner = SandboxRunner(os.environ["RELAY_SANDBOX_DOCKER"], os.environ["RELAY_SANDBOX_IMAGE"])
    first = runner.run(
        Job(
            language="python",
            code="""
import os, socket
from pathlib import Path
assert not os.getenv("RELAY_SANDBOX_TOKEN")
assert not Path("/var/run/docker.sock").exists()
assert not Path("/home/relay/tenant-data").exists()
try:
    Path("/opt/relay/canary").write_text("must fail")
except OSError:
    pass
else:
    raise RuntimeError("root filesystem is writable")
try:
    socket.create_connection(("198.51.100.1", 80), timeout=0.2)
except OSError:
    pass
else:
    raise RuntimeError("outbound network is available")
Path("artifacts/result.txt").write_text("isolated")
Path("artifacts/link").symlink_to("/etc/passwd")
Path("private").touch()
""",
        )
    )
    assert first.exit_code == 0 and [item.title for item in first.files] == ["result.txt"]
    second = runner.run(Job(language="shell", code="test ! -e private && test ! -e artifacts/result.txt"))
    assert second.exit_code == 0
    timeout = runner.run(Job(language="python", code="while True: pass"))
    assert timeout.exit_code == 124
    try:
        oversized = runner.run(Job(language="python", code="data = bytearray(512 * 1024 * 1024)"))
    except SandboxError:
        pass
    else:
        assert oversized.exit_code != 0


def test_pinned_transport_keeps_tls_name_and_blocks_redirect_targets():
    calls = []

    async def handler(request):
        calls.append((request.url.host, request.headers["Host"], request.extensions["sni_hostname"]))
        return httpx.Response(200, text="fixture")

    async def exercise():
        transport = mcp_client.PinnedTransport("https://fixture.example/mcp", "8.8.8.8")
        await transport.transport.aclose()
        transport.transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            assert (await client.get("https://fixture.example/mcp")).text == "fixture"
            with pytest.raises(MCPError, match="endpoint changed"):
                await client.get("https://fixture.example/other")

    asyncio.run(exercise())
    assert calls == [("8.8.8.8", "fixture.example", "fixture.example")]


def test_sandbox_rejects_runner_without_enforceable_limits(monkeypatch):
    import json
    import subprocess

    from relay import sandbox

    engine_info = {
        "OSType": "linux",
        "Runtimes": {"runsc": {}},
        "MemoryLimit": True,
        "SwapLimit": False,
        "CpuCfsQuota": True,
        "PidsLimit": True,
    }
    commands = []

    def run(command, **kwargs):
        commands.append(command[1])
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(engine_info).encode())

    monkeypatch.setattr(sandbox.subprocess, "run", run)
    runner = SandboxRunner(sys.executable, "sha256:" + "a" * 64)
    with pytest.raises(SandboxError, match="swap"):
        runner.run(Job(language="python", code="print('fixture')"))
    assert commands == ["info"]
    engine_info["SwapLimit"] = True
    runner.verify_capabilities()
