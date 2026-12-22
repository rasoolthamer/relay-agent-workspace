import html
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlparse, urlsplit

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from sqlalchemy import select

from .db import connections
from .mcp_client import MCPClientManager, MCPError, MCPUnavailable
from .sandbox import WASI_CODE_LIMIT, SandboxError, execute_sandbox, local_wasi, sandbox_enabled
from .search_quality import ranked, retrieval_query


class ToolError(Exception):
    pass


class TransientToolError(ToolError):
    pass


def transient(exc):
    if isinstance(exc, (TransientToolError, httpx.TimeoutException, httpx.NetworkError)):
        return True
    return isinstance(exc, httpx.HTTPStatusError) and (
        exc.response.status_code == 429 or exc.response.status_code >= 500
    )


def web_search(query, *, news=False):
    query = query.strip()
    if not query or len(query) > 300:
        raise ToolError("Enter a public search query of up to 300 characters")
    arabic = bool(re.search("[\u0600-\u06ff]", query))
    query = retrieval_query(query)
    region, language = ("EG", "ar") if arabic else ("US", "en")
    feeds = {
        "news": (
            "https://news.google.com/rss/search",
            {"q": query, "hl": language, "gl": region, "ceid": region + ":" + language},
        ),
        "web": ("https://www.bing.com/search", {"q": query, "format": "rss", "setlang": language}),
    }
    received = False
    for mode in ("news", "web") if news else ("web", "news"):
        url, params = feeds[mode]
        try:
            with httpx.stream("GET", url, params=params, timeout=8, follow_redirects=False) as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > 1500000:
                        raise ValueError("oversized feed")
            if b"<!ENTITY" in body.upper():
                continue
            items = ET.fromstring(body).findall("./channel/item")
            results = []
            received = True
            for item in items[:60]:
                link = item.findtext("link") or ""
                try:
                    parsed = urlparse(link)
                except ValueError:
                    continue
                title = html.unescape(item.findtext("title") or "").strip()
                if (
                    not title
                    or parsed.scheme != "https"
                    or not parsed.hostname
                    or parsed.username
                    or len(link) > 3000
                ):
                    continue
                snippet = html.unescape(re.sub("<[^>]*>", "", item.findtext("description") or ""))
                results.append(
                    {
                        "title": title[:190],
                        "url": link,
                        "source": item.findtext("source") or parsed.hostname,
                        "date": (item.findtext("pubDate") or "")[:25],
                        "snippet": snippet[:220] if mode == "web" else "",
                    }
                )
            results = ranked(query, results)
            if results:
                return {"results": results}
        except (httpx.HTTPError, ET.ParseError, ValueError):
            continue
    if received:
        return {"results": []}
    raise ToolError("لم تصل نتائج بحث صالحة. جرّب صياغة بحث أخرى أو أعد المحاولة لاحقًا.")


def model_catalog(authors):
    """Read public publisher metadata only. No caller-provided URLs or credentials."""
    from concurrent.futures import ThreadPoolExecutor

    def fetch(author):
        try:
            with httpx.stream(
                "GET",
                "https://huggingface.co/api/models",
                params={
                    "author": author,
                    "sort": "downloads",
                    "limit": 80,
                    "expand": ["tags", "createdAt", "safetensors"],
                },
                timeout=10,
                follow_redirects=False,
            ) as response:
                response.raise_for_status()
                raw = bytearray()
                for block in response.iter_bytes():
                    raw.extend(block)
                    if len(raw) > 2_000_000:
                        return []
            candidates = []
            for m in json.loads(raw):
                slug = m["id"]
                tags = m.get("tags", [])
                if not re.fullmatch(r"[\w.-]+/[\w.-]+", slug) or slug.split("/")[0].lower() != author.lower():
                    continue
                if not {"text-generation", "image-text-to-text"}.intersection(tags) or any(
                    t in slug.lower()
                    for t in (
                        "guard",
                        "ocr",
                        "diffusion",
                        "qat",
                        "embed",
                        "vision",
                        "audio",
                        "math",
                        "reward",
                        "tts",
                        "-vl",
                        "base",
                        "gguf",
                        "awq",
                        "gptq",
                        "embedding",
                        "rerank",
                        "fp8",
                        "int4",
                        "int8",
                    )
                ):
                    continue
                count = (m.get("safetensors") or {}).get("total")
                nominal = re.search(r"[-_](\d+(?:\.\d+)?)b\b", slug, re.I)
                if not count and nominal:
                    count = float(nominal.group(1)) * 1e9
                if not count or count < 1e9:
                    continue
                label = "tensors" if (m.get("safetensors") or {}).get("total") else "nominal"
                license_tag = next((x for x in tags if x.startswith("license:")), "license:unknown")
                paper = next(
                    (x.replace("arxiv:", "https://arxiv.org/abs/") for x in tags if x.startswith("arxiv:")),
                    "",
                )
                date = m.get("createdAt", "")[:10]
                candidates.append(
                    dict(
                        title=slug,
                        url="https://huggingface.co/" + slug,
                        snippet=f"{count / 1e9:.2f}B {label}, repo created {date}, {license_tag} {paper}",
                        date=date,
                        large=count > 36e9,
                    )
                )
            candidates.sort(key=lambda x: x["date"], reverse=True)
            candidates.sort(key=lambda x: x["large"])
            return candidates[:3]
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            return []

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = [row for group in pool.map(fetch, authors) for row in group]

    def crosscheck(item):
        # Only read bounded public JSON, never execute model repository code.
        try:
            with httpx.stream(
                "GET",
                item["url"] + "/raw/main/config.json",
                timeout=6,
                follow_redirects=False,
                trust_env=False,
            ) as response:
                response.raise_for_status()
                buf = bytearray()
                for block in response.iter_bytes():
                    buf.extend(block)
                    if len(buf) > 262144:
                        return
            cfg = json.loads(buf)
            cap = cfg.get("text_config", cfg).get("max_position_embeddings")
            if type(cap) is int and cap > 0:
                item["snippet"] += " ctx=" + str(cap)
        except (httpx.HTTPError, ValueError, AttributeError, RecursionError):
            return

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(crosscheck, results))
    if not results:
        raise ToolError("No publisher metadata found. Check publisher slugs.")
    return {"results": results}


LOCAL = {
    "models.search": (
        "Search public Hugging Face model metadata by publisher usernames.",
        {
            "authors": {
                "type": "array",
                "minItems": 1,
                "maxItems": 6,
                "uniqueItems": True,
                "items": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,50}$"},
            }
        },
    ),
    "web.search": (
        "Search public web pages or current news. Never send private information.",
        {
            "query": {"type": "string", "minLength": 1, "maxLength": 300},
            "news": {"type": "boolean"},
        },
    ),
    "workspace.observation": (
        "Read a stored result. Copy observation_id from steps into id. Optional query searches from offset.",
        {
            "id": {"type": "string", "pattern": "^[a-f0-9-]{36}$"},
            "offset": {"type": "integer", "minimum": 0, "maximum": 16777216},
            "query": {"type": "string", "maxLength": 200},
        },
    ),
    "sandbox.run": (
        "Run Python or shell in a temporary offline sandbox and save UTF-8 text artifacts",
        {
            "language": {"enum": ["python", "shell"]},
            "code": {"type": "string", "minLength": 1, "maxLength": 8000},
        },
    ),
    "sample.inbox": ("Read a fictional inbox", {"query": {"type": "string", "maxLength": 120}}),
    "sample.fail": ("Simulate a tool failure", {}),
    "workspace.artifact": (
        "Save a file. Include extension in title. Use CSV text for xlsx, headings for pptx, plain text for pdf/docx/md, valid JSON for json.",
        {
            "title": {"type": "string", "minLength": 1, "maxLength": 120},
            "text": {"type": "string", "minLength": 1, "maxLength": 12000},
        },
    ),
    "sample.outbox": (
        "Record a fictional email in this workspace. No email is delivered.",
        {
            "to": {"type": "string", "minLength": 1, "maxLength": 254},
            "text": {"type": "string", "minLength": 1, "maxLength": 4000},
        },
    ),
}


def local_argument_schema(tool):
    fields = LOCAL[tool][1]
    if tool == "sandbox.run" and local_wasi():
        fields = {
            **fields,
            "language": {"enum": ["python"]},
            "code": {**fields["code"], "maxLength": WASI_CODE_LIMIT},
        }
    return {
        "type": "object",
        "properties": fields,
        "required": {"web.search": ["query"], "workspace.observation": ["id"]}.get(
            tool, list(LOCAL[tool][1])
        ),
        "additionalProperties": False,
    }


APP_TOOLS = {
    "GMAIL_FETCH_EMAILS": ("gmail", "Read and search email from an authorized inbox"),
    "GMAIL_SEND_EMAIL": ("gmail", "Send an email to real recipients"),
    "GOOGLECALENDAR_EVENTS_LIST": ("googlecalendar", "Read calendar events and meetings"),
    "NOTION_SEARCH_NOTION_PAGE": ("notion", "Search connected Notion pages"),
    "GOOGLEDRIVE_FIND_FILE": ("googledrive", "Find connected Drive files"),
    "GITHUB_LIST_PULL_REQUESTS": ("github", "Read pull requests from a connected GitHub repository"),
    "SLACK_LIST_ALL_CHANNELS": ("slack", "List connected Slack channels"),
}
SENSITIVE = {"GMAIL_SEND_EMAIL", "sample.outbox"}
BACKGROUND = set(APP_TOOLS) - SENSITIVE | {"sample.inbox", "workspace.artifact", "sample.fail"}
APPS = sorted({item[0] for item in APP_TOOLS.values()})
API = "https://backend.composio.dev/api/v3.1"


def json_bytes_read(method, url, *, headers, payload=None, params=None):
    deadline = time.monotonic() + 25
    with httpx.Client(timeout=httpx.Timeout(10.0), follow_redirects=False) as client:
        with client.stream(method, url, headers=headers, json=payload, params=params) as response:
            response.raise_for_status()
            body = bytearray()
            for chunk in response.iter_bytes():
                if time.monotonic() > deadline:
                    raise httpx.ReadTimeout("Provider response deadline exceeded")
                body.extend(chunk)
                if len(body) > 2_000_000:
                    raise ToolError("Provider response exceeded the size limit")
            data = json.loads(body)
    if not isinstance(data, dict):
        raise ToolError("Provider returned an invalid response")
    return data


def forbid_external_schema_refs(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "$id" or (
                key in {"$ref", "$dynamicRef", "$recursiveRef"}
                and (not isinstance(item, str) or not item.startswith("#"))
            ):
                raise ToolError("Tool schema contains an unsupported reference")
            forbid_external_schema_refs(item)
    elif isinstance(value, list):
        for item in value:
            forbid_external_schema_refs(item)


class ToolRouter:
    def __init__(self, engine, mcp=None):
        self.engine = engine
        self.mcp = mcp or MCPClientManager()
        self.key = os.getenv("COMPOSIO_API_KEY")
        self.demo = os.getenv("RELAY_MODEL_MODE", "demo") == "demo"

    def request(self, method, path, payload=None):
        if not self.key:
            raise ToolError("Composio is unconfigured")
        return json_bytes_read(method, API + path, headers={"x-api-key": self.key}, payload=payload)

    def link(self, owner, app):
        config = os.getenv("COMPOSIO_AUTH_" + app.upper())
        if app not in APPS or not config or os.getenv("COMPOSIO_VERIFIED_OAUTH") != "1":
            raise ToolError("Verified OAuth and an app auth configuration are required")
        data = self.request("POST", "/connected_accounts/link", {"auth_config_id": config, "user_id": owner})
        url = data.get("redirect_url", "")
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in {"connect.composio.dev", "connect.composio.com"}:
            raise ToolError("Unexpected OAuth URL")
        return url

    def complete(self, owner, session_uri):
        if os.getenv("COMPOSIO_VERIFIED_OAUTH") != "1":
            raise ToolError("Verified OAuth is disabled")
        data = self.request(
            "POST", "/connected_accounts/complete_auth", {"session_uri": session_uri, "user_id": owner}
        )
        app, account = data.get("toolkit_slug"), data.get("connected_account_id")
        if (
            app not in APPS
            or not isinstance(account, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{3,100}", account)
        ):
            raise ToolError("Unexpected connection response")
        return app, account

    def account(self, owner, app):
        with self.engine.connect() as conn:
            account = conn.execute(
                select(connections.c.account).where(connections.c.owner == owner, connections.c.app == app)
            ).scalar()
        if not account:
            raise ToolError(f"Connect {app} before using this tool")
        data = self.request("GET", "/connected_accounts/" + account)
        if (
            data.get("status") != "ACTIVE"
            or data.get("user_id") != owner
            or data.get("toolkit", {}).get("slug") != app
            or data.get("is_disabled")
            or data.get("experimental", {}).get("account_type", "PRIVATE") != "PRIVATE"
        ):
            raise ToolError(f"{app} connection requires reauthorization")
        return account

    def read_only(self, owner, tool):
        if tool.startswith("mcp."):
            try:
                return self.mcp.lookup(owner, tool)[1].read_only
            except MCPError:
                return False
        return tool in (set(APP_TOOLS) - SENSITIVE) | {
            "sample.inbox",
            "workspace.observation",
            "web.search",
            "models.search",
        }

    def needs_approval(self, owner, tool):
        return tool in SENSITIVE or (tool.startswith("mcp.") and not self.read_only(owner, tool))

    def mcp_operation(self, owner, tool, action=None):
        try:
            return self.mcp.perform(owner, tool, action)
        except MCPUnavailable as exc:
            raise TransientToolError(str(exc)) from None
        except MCPError as exc:
            raise ToolError(str(exc)) from None

    def catalog(self, scope, origin, owner=None):
        allowed = (set(LOCAL) - {"sample.fail", "sample.inbox", "sample.outbox"}) | set(APP_TOOLS)
        if self.demo:
            allowed |= set(LOCAL)
        if self.demo:
            allowed.discard("web.search")
            allowed.discard("models.search")
        if not sandbox_enabled():
            allowed.discard("sandbox.run")
        if origin != "manual":
            allowed &= set(scope) & BACKGROUND
        entries = {name: LOCAL[name][0] if name in LOCAL else APP_TOOLS[name][1] for name in sorted(allowed)}
        if "sandbox.run" in entries and local_wasi():
            entries["sandbox.run"] = (
                "Offline Python WASI. Standard library only. No numpy, pandas, pip, shell, network or "
                "writable filesystem. Print results to stdout. Save files separately with workspace.artifact."
            )
        if owner and origin == "manual":
            for name, description in self.mcp.catalog(owner).items():
                mode = "read-only" if self.read_only(owner, name) else "approval required"
                entries[name] = f"{description} ({mode})"
        return entries

    def discover(self, tool, owner=None):
        if tool.startswith("mcp."):
            definition = self.mcp_operation(owner, tool)
            self.validate_schema(definition["schema"])
            return definition
        if tool in LOCAL:
            return {"schema": local_argument_schema(tool), "version": "local"}
        data = self.request("GET", "/tools/" + tool)
        schema = data.get("input_parameters")
        version = data.get("version")
        if not isinstance(schema, dict) or not isinstance(version, str) or data.get("slug") != tool:
            raise ToolError("Invalid tool metadata")
        if "properties" not in schema:
            if any(not isinstance(value, dict) for value in schema.values()):
                raise ToolError("Unsupported tool schema")
            schema = {
                "type": "object",
                "properties": {
                    name: {k: v for k, v in value.items() if k != "required" or isinstance(v, list)}
                    for name, value in schema.items()
                },
                "required": [name for name, value in schema.items() if value.get("required") is True],
            }
        schema = {**schema, "additionalProperties": False}
        self.validate_schema(schema)
        return {"schema": schema, "version": version}

    def validate_schema(self, schema):
        forbid_external_schema_refs(schema)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError:
            raise ToolError("Provider returned an invalid tool schema") from None

    def prepare(self, owner, tool, arguments, definition):
        if len(json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode()) > 34000:
            raise ToolError("Tool parameters exceed the size limit")
        if tool == "workspace.observation" and isinstance(arguments, dict):
            arguments = dict(arguments)
            if "observation_id" in arguments and "id" not in arguments:
                arguments["id"] = arguments.pop("observation_id")
            offset = arguments.setdefault("offset", 0)
            if isinstance(offset, str) and re.fullmatch("[0-9]{1,6}", offset):
                arguments["offset"] = int(offset)
        schema = definition["schema"]
        issue = next(Draft202012Validator(schema).iter_errors(arguments), None)
        if issue:
            fields = list(schema.get("properties", {}))
            missing = [
                key
                for key in schema.get("required", [])
                if isinstance(arguments, dict) and key not in arguments
            ]
            field = next(iter(issue.path), None)
            label = field if field in fields else "arguments"
            hint = (
                "Missing required fields: " + ", ".join(missing)
                if missing
                else f"Check {label} ({issue.validator}). Allowed fields: " + ", ".join(fields)
            )
            if tool == "workspace.observation":
                hint += " Copy steps[].observation_id into id. Use offset 0 or next_offset."
            raise ToolError(f"{tool}: {hint[:380]}")
        if tool == "workspace.observation":
            arguments["offset"] = int(arguments["offset"])
        account = self.account(owner, APP_TOOLS[tool][0]) if tool in APP_TOOLS else None
        return {"tool": tool, "arguments": arguments, "version": definition["version"], "account": account}

    def execute(self, owner, action):
        tool, args = action["tool"], action["arguments"]
        if tool.startswith("mcp."):
            result = self.mcp_operation(owner, tool, action)
            if tool == "mcp.nexus.web_extract":
                data = result.get("structured_content") if isinstance(result, dict) else None
                if (
                    not isinstance(data, dict)
                    or not isinstance(data.get("content"), str)
                    or not data["content"].strip()
                    or not isinstance(data.get("url"), str)
                    or not data["url"].startswith(("https://", "http://"))
                ):
                    raise ToolError("Nexus returned no usable passage. Try another public source.")
            return result
        if tool == "models.search":
            return model_catalog(args["authors"])
        if tool == "web.search":
            return web_search(args["query"], news=args.get("news", False))
        if tool == "sandbox.run":
            try:
                return execute_sandbox(args)
            except SandboxError as exc:
                raise ToolError(str(exc)) from None
        if tool == "workspace.observation":
            from .harness import observation_page

            with self.engine.connect() as conn:
                page = observation_page(
                    conn, owner, action["run_id"], args["id"], args["offset"], args.get("query")
                )
            if page is None:
                raise ToolError("Observation was not found in this run")
            return page
        if tool == "sample.inbox":
            messages = [
                {"subject": "Design review", "snippet": "Thursday at 10. Bring the revised navigation."},
                {"subject": "Weekly notes", "snippet": "The draft is ready for a second pass."},
            ]
            keyword = args["query"].casefold()
            return {
                "adapter": "fictional",
                "messages": [m for m in messages if keyword in json.dumps(m).casefold()],
            }
        if tool == "sample.fail":
            raise ToolError("Fictional inbox failed. No successful result was recorded.")
        if tool in {"workspace.artifact", "sample.outbox"}:
            return {"saved": True}
        if self.account(owner, APP_TOOLS[tool][0]) != action["account"]:
            raise ToolError("Connected account changed after preparation")
        data = self.request(
            "POST",
            "/tools/execute/" + tool,
            {
                "arguments": args,
                "connected_account_id": action["account"],
                "user_id": owner,
                "version": action["version"],
            },
        )
        if (
            data.get("successful") is not True
            or data.get("error")
            or not isinstance(data.get("data"), (dict, list))
        ):
            raise ToolError("Connected application did not confirm tool success")
        serialized = json.dumps(data["data"], ensure_ascii=False).encode()
        if len(serialized) > 120000:
            return {"preview": serialized[:88000].decode(errors="ignore"), "provider_truncated": True}
        if len(serialized) <= 1600:
            return {"preview": serialized.decode(), "truncated": False}
        return {"data": data["data"]}
