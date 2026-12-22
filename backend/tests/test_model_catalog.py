import json
from contextlib import contextmanager

import httpx
import pytest
from fastapi.testclient import TestClient
from test_workspace import account, get

from relay import providers
from relay.model import CompatibleModel, public_json
from relay.tools import ToolError
from relay.worker import Worker


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("RELAY_MODEL_MODE", "compatible")
    monkeypatch.setenv("RELAY_MODEL_BASE_URL", "https://primary.example.test/v1")
    monkeypatch.setenv("RELAY_MODEL", "main")
    monkeypatch.setenv("RELAY_MODEL_API_KEY", "primary-fixture-key")
    monkeypatch.setenv("RELAY_LOCAL_OLLAMA", "1")
    for p in providers.PROVIDERS.values():
        if p.key_env:
            monkeypatch.delenv(p.key_env, raising=False)
    monkeypatch.setattr(providers, "_CACHE", {})

    def models(url, **kwargs):
        assert not kwargs.get("headers", {}).get("Authorization")
        if url.endswith("/api/tags"):
            data = {
                "models": [
                    {"name": "llama:latest", "capabilities": ["completion"]},
                    {"name": "cloud-llm", "remote_host": "cloud.example"},
                    {"name": "embed:latest", "capabilities": ["embedding"]},
                ]
            }
        else:
            model = {
                "id": "sample/chat:free",
                "pricing": {"prompt": "0", "completion": "0"},
                "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            }
            data = {
                "data": [
                    model,
                    dict(model, id="org/not-free:free", pricing={"prompt": "0", "completion": "1"}),
                    dict(model, id="org/paid"),
                    dict(model, id="org/audio:free", architecture={}),
                    dict(model, id="invalid::a:free"),
                ]
            }
        return httpx.Response(200, request=httpx.Request("GET", url), json=data)

    monkeypatch.setattr(httpx, "get", models)


def test_authenticated_picker_filters_and_rejects_unconfigured(workspace, configured):
    _, app = workspace
    assert TestClient(app).get("/api/model-catalog").status_code == 401
    client = account(app)
    catalog = client.get("/api/model-catalog").json()
    assert "primary-fixture-key" not in json.dumps(catalog)
    groups = {p["id"]: p for p in catalog["providers"]}
    assert catalog["default"] == "main"
    assert not groups["openrouter"]["configured"]
    assert [m["id"] for m in groups["kilo"]["models"]] == ["kilo::sample/chat:free"]
    assert client.get("/api/models").json() == ["main", "ollama::llama:latest", "kilo::sample/chat:free"]
    for model in (
        "https://example.test",
        "openrouter::sample/chat:free",
        "kilo::org/not-free:free",
        "kilo::org/paid",
        "ollama::cloud-llm",
        "ollama::embed:latest",
        "orca::deepseek/deepseek-v4-pro",
    ):
        assert client.post("/api/runs", json={"prompt": "Hi", "model": model}).status_code == 422


@pytest.mark.parametrize(
    "name,base,auth",
    [
        ("ollama::llama:latest", "http://127.0.0.1:11434/v1", None),
        ("kilo::sample/chat:free", "https://ai-gateway.kilo.ai/api/v1", None),
        ("openrouter::sample/chat:free", "https://openrouter.ai/api/v1", "Bearer second-key"),
    ],
)
def test_routing_and_usage(workspace, configured, monkeypatch, name, base, auth):
    engine, app = workspace
    monkeypatch.setenv("OPENROUTER_API_KEY", "second-key")
    client = account(app)
    other = account(app, "other-usage@example.test")

    @contextmanager
    def stream(method, url, **options):
        assert url == base + "/chat/completions"
        assert options["headers"].get("Authorization") == auth
        payload = options["json"]
        assert payload["model"] == name.split("::", 1)[1]
        assert "primary-fixture-key" not in str(options)
        if name.startswith("openrouter"):
            assert payload["provider"]["max_price"] == {"prompt": 0, "completion": 0}
        content = '<think>private</think>{"kind":"finish","answer":"ok"}'
        event = {
            "choices": [{"delta": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 42, "completion_tokens": 8},
        }
        yield httpx.Response(
            200, request=httpx.Request(method, url), text="data: " + json.dumps(event) + "\n\ndata: [DONE]\n"
        )

    monkeypatch.setattr(httpx, "stream", stream)
    run_id = client.post("/api/runs", json={"prompt": "Say ok", "model": name}).json()["id"]
    Worker(engine).tick()
    data = get(client, run_id)
    assert data["run"]["result"] == "ok" and data["run"]["tokens"] == 50
    assert data["run"]["cost"] == 0
    assert "private" not in json.dumps(data)
    assert client.get("/api/usage", params={"model": name}).json()["daily"] == 1
    assert other.get("/api/usage", params={"model": name}).json()["daily"] == 0


def test_failure_never_uses_primary_or_paid_route(configured, monkeypatch):
    model = CompatibleModel()
    monkeypatch.setenv("OPENROUTER_API_KEY", "secondary")
    model.select_model("openrouter::sample/chat:free")
    assert model.key == "secondary"
    model.select_model("main")
    assert model.key == "primary-fixture-key"
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(ToolError):
        model.select_model("openrouter::sample/chat:free")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "test")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "../other")
    assert not providers.configured("cloudflare")
    assert public_json("<thought>hidden") == ""
    assert public_json('<thought>hidden</thought>{"kind":"finish"}') == '{"kind":"finish"}'
