"""Operator-registered, workspace-scoped MCP connections."""

import asyncio
import ipaddress
import json
import os
import socket
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field, model_validator


class MCPError(Exception):
    pass


class MCPUnavailable(MCPError):
    pass


Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")]
RemoteName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,100}$")]
SecretRef = Annotated[str, Field(pattern=r"^RELAY_MCP_SECRET_[A-Z0-9_]{1,60}$")]


class MCPTool(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: RemoteName
    description: str = Field(min_length=1, max_length=150)
    read_only: bool = False


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: Name
    owner: UUID
    transport: Literal["stdio", "http"]
    tools: dict[Name, MCPTool] = Field(min_length=1, max_length=12)
    endpoint: str | None = Field(default=None, max_length=500)
    bearer_env: SecretRef | None = None
    stdio_timeout: int | None = Field(default=None, ge=1, le=45)
    command: str | None = Field(default=None, max_length=500)
    args: tuple[Annotated[str, Field(max_length=500)], ...] = Field(default=(), max_length=12)
    env: dict[Name, SecretRef] = Field(default_factory=dict, max_length=6)

    @model_validator(mode="after")
    def validate_transport(self):
        if self.transport == "http":
            parts = urlsplit(self.endpoint or "")
            if (
                parts.scheme != "https"
                or not parts.hostname
                or parts.port not in (None, 443)
                or parts.username
                or parts.password
                or parts.query
                or parts.fragment
                or self.command
                or self.args
                or self.env
                or self.stdio_timeout
            ):
                raise ValueError("HTTP MCP requires a fixed HTTPS endpoint without URL credentials")
        elif not self.command or not Path(self.command).is_absolute() or self.endpoint or self.bearer_env:
            raise ValueError("stdio MCP requires an absolute trusted executable")
        return self

    def secret(self, key):
        value = os.getenv(key) if key else None
        if key and not value:
            raise MCPError("MCP authentication is unconfigured")
        return value


class LimitedStream(httpx.AsyncByteStream):
    def __init__(self, stream):
        self.stream = stream

    async def __aiter__(self):
        total = 0
        async for chunk in self.stream:
            total += len(chunk)
            if total > 1_000_000:
                raise MCPError("MCP response exceeded the transport limit")
            yield chunk

    async def aclose(self):
        await self.stream.aclose()


class PinnedTransport(httpx.AsyncBaseTransport):
    def __init__(self, url, address):
        self.url = httpx.URL(url)
        self.address = address
        self.transport = httpx.AsyncHTTPTransport(trust_env=False)

    async def handle_async_request(self, request):
        if request.url != self.url:
            raise MCPError("MCP endpoint changed during the session")
        request.extensions["sni_hostname"] = self.url.host
        request.headers["Host"] = self.url.host
        request.headers["Accept-Encoding"] = "identity"
        request.url = self.url.copy_with(host=self.address)
        response = await self.transport.handle_async_request(request)
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            await response.aclose()
            raise MCPError("Compressed MCP responses are disabled")
        response.stream = LimitedStream(response.stream)
        return response

    async def aclose(self):
        await self.transport.aclose()


async def resolve_public(host):
    records = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = list(dict.fromkeys(ipaddress.ip_address(record[4][0]) for record in records))
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses):
        raise MCPError("MCP endpoint must resolve exclusively to public addresses")
    return str(addresses[0])


def is_transient(exc):
    if isinstance(exc, BaseExceptionGroup):
        return all(is_transient(item) for item in exc.exceptions)
    if isinstance(exc, (TimeoutError, httpx.NetworkError, httpx.TimeoutException)):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and (
        exc.response.status_code == 429 or exc.response.status_code >= 500
    )


class MCPClientManager:
    def __init__(self, registrations=None):
        self.servers = {}
        if registrations is None:
            registrations = json.loads(os.getenv("RELAY_MCP_SERVERS", "[]"))
        if not isinstance(registrations, list) or len(registrations) > 50:
            raise ValueError("MCP registration list exceeds its limit")
        for item in registrations:
            self.register(Registration.model_validate(item))

    def register(self, config):
        key = (str(config.owner), config.name)
        if key in self.servers or len(self.servers) >= 50:
            raise ValueError("MCP registration name already exists or registry is full")
        refs = {config.bearer_env, *config.env.values()} - {None}
        for prior in self.servers.values():
            if config.owner != prior.owner and refs & {prior.bearer_env, *prior.env.values()}:
                raise ValueError("MCP credential references must be exclusive to one workspace")
        self.servers[key] = config

    def unregister(self, owner, name):
        self.servers.pop((owner, name), None)

    def catalog(self, owner):
        return {
            f"mcp.{name}.{alias}": tool.description
            for (workspace, name), server in self.servers.items()
            if workspace == owner
            for alias, tool in server.tools.items()
        }

    def lookup(self, owner, name):
        parts = name.split(".")
        if len(parts) == 3 and parts[0] == "mcp":
            config = self.servers.get((owner, parts[1]))
            if config and parts[2] in config.tools:
                return config, config.tools[parts[2]]
        raise MCPError("MCP tool is outside the workspace policy")

    @asynccontextmanager
    async def session(self, config):
        if config.transport == "stdio":
            env = {name: config.secret(key) for name, key in config.env.items()}
            with open(os.devnull, "w", encoding="utf-8") as errors:  # noqa: ASYNC230 -- OS null device for subprocess stderr
                params = StdioServerParameters(
                    command=config.command,
                    args=list(config.args),
                    env=env,
                    cwd=str(Path(config.command).parent),
                )
                async with stdio_client(params, errlog=errors) as streams:
                    async with ClientSession(
                        *streams, read_timeout_seconds=timedelta(seconds=config.stdio_timeout or 8)
                    ) as session:
                        await session.initialize()
                        yield session
        else:
            address = await resolve_public(urlsplit(config.endpoint).hostname)
            token = config.secret(config.bearer_env)
            headers = {"Authorization": "Bearer " + token} if token else {}
            transport = PinnedTransport(config.endpoint, address)
            async with httpx.AsyncClient(
                transport=transport, headers=headers, trust_env=False, timeout=8
            ) as http:
                async with streamable_http_client(config.endpoint, http_client=http) as (read, write, _):
                    async with ClientSession(
                        read, write, read_timeout_seconds=timedelta(seconds=8)
                    ) as session:
                        await session.initialize()
                        yield session

    async def metadata(self, session, remote):
        cursor = None
        for _ in range(6):
            page = await session.list_tools(cursor=cursor) if cursor else await session.list_tools()
            for tool in page.tools:
                if tool.name == remote.name:
                    return tool.inputSchema
            cursor = page.nextCursor
            if not cursor:
                break
        raise MCPError("Registered MCP tool was not advertised by its server")

    def binding(self, config, remote, schema):
        from .store import fingerprint

        secret_refs = [config.bearer_env] if config.bearer_env else []
        secret_refs += sorted(config.env.values())
        return fingerprint(
            [
                config.model_dump(
                    mode="json", exclude={"stdio_timeout"} if config.stdio_timeout is None else set()
                ),
                remote.name,
                schema,
                [fingerprint(config.secret(ref)) for ref in secret_refs],
            ]
        )

    async def operation(self, owner, tool, action=None):
        config, remote = self.lookup(owner, tool)
        async with asyncio.timeout(max(22, (config.stdio_timeout or 0) + 12)):
            async with self.session(config) as session:
                schema = await self.metadata(session, remote)
                if len(json.dumps(schema).encode()) > 16000:
                    raise MCPError("MCP schema exceeds its limit")
                version = self.binding(config, remote, schema)
                if action is None:
                    return {"schema": schema, "version": version}
                if action["version"] != version:
                    raise MCPError("MCP tool registration or schema changed after discovery")
                result = await session.call_tool(remote.name, arguments=action["arguments"])
                if result.isError:
                    raise MCPError("MCP tool reported failure")
                outcome = {"text": [item.text for item in result.content if item.type == "text"]}
                if result.structuredContent is not None:
                    outcome["structured_content"] = result.structuredContent
                if not outcome["text"] and "structured_content" not in outcome:
                    raise MCPError("MCP tool returned no supported content")
                if len(json.dumps(outcome, ensure_ascii=False).encode()) > 120000:
                    raise MCPError("MCP tool output exceeded its limit")
                return outcome

    def perform(self, owner, tool, action=None):
        try:
            return asyncio.run(self.operation(owner, tool, action))
        except MCPError:
            raise
        except Exception as exc:
            if is_transient(exc):
                raise MCPUnavailable("MCP server temporarily unavailable") from None
            raise MCPError("MCP connection or tool operation failed") from None
