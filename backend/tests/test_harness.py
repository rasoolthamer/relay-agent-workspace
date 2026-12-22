from threading import Barrier

import pytest
from sqlalchemy import select, update
from test_workspace import account, get, submit

from relay.db import now, observations, runs, transaction
from relay.harness import ContextManager, size
from relay.model import BatchCall, CompatibleModel, Decision, DelegateTask, PlanStep
from relay.tools import ToolError, ToolRouter
from relay.worker import Worker, claim


def test_context_keeps_observation_reference_when_compacting():
    context = {
        "prompt": "Keep the explicit request.",
        "tools": {"read": "Read"},
        "recent_turns": [{"answer": "x" * 500}],
        "memories": ["useful", "y" * 500],
        "steps": [{"tool": "read", "observation_id": "abc", "result": {"output": "z" * 2000}}],
    }
    compact = ContextManager().fit(context, 360)
    assert size(compact) <= 360
    assert compact["prompt"] == context["prompt"]
    assert compact["steps"] == [{"tool": "read", "observation_id": "abc", "result": {"omitted": True}}]
    assert len(context["recent_turns"]) == 1


def test_compatible_budget_blocks_before_sending_request(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    monkeypatch.setenv("RELAY_MAX_TOKENS", "1000")
    monkeypatch.setenv("RELAY_MODEL_API_KEY", "fixture-only")
    model = CompatibleModel()

    def reject(*args, **kwargs):
        pytest.fail("model request bypassed preflight budget")

    monkeypatch.setattr(model, "decide", reject)
    run_id = submit(client, "x" * 1200)
    Worker(engine, model=model).tick()
    assert "budget" in get(client, run_id)["run"]["error"]


def test_model_reserves_before_call_and_accounts_for_usage(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    monkeypatch.setenv("RELAY_MODEL_API_KEY", "fixture-only")
    monkeypatch.setenv("RELAY_MAX_TOKENS", "6500")
    run_id = submit(client, "Summarize today's options")
    model = CompatibleModel()

    def choose(context, *, output_limit, usage_fallback):
        assert 160 <= output_limit <= 900
        with engine.connect() as conn:
            cp = conn.execute(select(runs.c.checkpoint).where(runs.c.id == run_id)).scalar_one()
        assert 900 <= cp["tokens"] == usage_fallback <= 6500
        return Decision(kind="finish", answer="Options summarized"), 44

    monkeypatch.setattr(model, "decide", choose)
    Worker(engine, model=model).tick()
    assert get(client, run_id)["run"]["tokens"] == 44


def test_large_observation_is_durable_and_owned(workspace, monkeypatch):
    engine, app = workspace
    owner, other = account(app), account(app, "other@example.test")
    router = ToolRouter(engine)
    original = router.execute

    def execute(workspace_id, action):
        if action["tool"] == "sample.inbox":
            return {"large": "0123456789" * 600}
        return original(workspace_id, action)

    monkeypatch.setattr(router, "execute", execute)

    class Model:
        def decide(self, context):
            if context["steps"]:
                assert context["steps"][0]["observation_id"]
                return Decision(kind="finish", answer="Recorded response"), 0
            if context["selected"]:
                return Decision(kind="call", tool="sample.inbox", arguments={"query": ""}), 0
            return Decision(kind="discover", tool="sample.inbox"), 0

    run_id = submit(owner, "Read large observation")
    Worker(engine, router=router, model=Model()).tick()
    assert get(owner, run_id)["run"]["state"] == "completed"
    with engine.connect() as conn:
        identifier = conn.execute(select(observations.c.id)).scalar_one()
        cp = conn.execute(select(runs.c.checkpoint).where(runs.c.id == run_id)).scalar_one()
    assert "large" not in cp["steps"][0]["result"]
    endpoint = f"/api/runs/{run_id}/observations/{identifier}"
    first = owner.get(endpoint).json()
    assert len(first["text"]) == 4000 and first["next_offset"] == 4000
    assert owner.get(endpoint, params={"offset": 4000}).json()["next_offset"] is None
    assert other.get(endpoint).status_code == 404


def test_independent_calls_execute_in_parallel_and_recover(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    router = ToolRouter(engine)
    barrier = Barrier(2)
    seen = []

    def execute(owner, action):
        barrier.wait(5)
        seen.append(action["arguments"]["query"])
        return {"rows": [action["arguments"]["query"]]}

    monkeypatch.setattr(router, "execute", execute)

    class Model:
        def decide(self, context):
            if not context["plan"]:
                return Decision(
                    kind="plan", plan=[PlanStep(objective="Read design"), PlanStep(objective="Read notes")]
                ), 0
            if not context["steps"]:
                return Decision(
                    kind="batch",
                    calls=[
                        BatchCall(tool="sample.inbox", arguments={"query": "design"}, step=0),
                        BatchCall(tool="sample.inbox", arguments={"query": "notes"}, step=1),
                    ],
                ), 0
            return Decision(kind="finish", answer="Compared both sets of notes"), 0

    identifier = submit(client, "Compare two independently retrieved sources")
    worker = Worker(engine, model=Model(), router=router)
    job = claim(engine)
    assert worker.advance(job)
    assert worker.advance(job)
    with transaction(engine) as conn:
        conn.execute(update(runs).where(runs.c.id == identifier).values(lease_until=now() - 1))
    assert worker.tick()
    assert sorted(seen) == ["design", "notes"]
    assert get(client, identifier)["run"]["state"] == "completed"


def test_read_failure_can_replan_and_parallel_writes_are_rejected(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    router = ToolRouter(engine)
    original = router.execute

    def execute(owner, action):
        if action["tool"] == "sample.inbox" and action["arguments"]["query"] == "unavailable":
            raise ToolError("Source unavailable")
        return original(owner, action)

    monkeypatch.setattr(router, "execute", execute)

    class Model:
        def decide(self, context):
            plan = context["plan"]
            if not plan:
                return Decision(kind="plan", plan=[PlanStep(objective="Read primary")]), 0
            if context["failures"] and plan[0]["objective"] == "Read primary":
                return Decision(kind="plan", plan=[PlanStep(objective="Read secondary")]), 0
            if context["steps"]:
                return Decision(kind="finish", answer="Used secondary source"), 0
            if context["selected"]:
                value = "unavailable" if plan[0]["objective"] == "Read primary" else "design"
                return Decision(kind="call", tool="sample.inbox", arguments={"query": value}, step=0), 0
            return Decision(kind="discover", tool="sample.inbox"), 0

    identifier = submit(client, "Read a source, use fallback if needed")
    worker = Worker(engine, model=Model(), router=router)
    worker.tick()
    result = get(client, identifier)
    assert result["run"]["result"] == "Used secondary source"
    assert sum(event["kind"] == "plan_saved" for event in result["events"]) == 2
    assert any(event["kind"] == "tool_failed" for event in result["events"])
    decision = Decision(
        kind="batch",
        calls=[
            BatchCall(tool="sample.inbox", step=0),
            BatchCall(tool="workspace.artifact", step=1),
        ],
    )
    cp = {"steps": [], "plan": [{"depends_on": []}, {"depends_on": []}]}
    with pytest.raises(ToolError, match="read-only"):
        worker.stage_parallel(cp, decision, router.catalog([], "manual"), "unused")


def test_delegates_receive_isolated_contexts_and_aggregate(workspace):
    engine, app = workspace
    client = account(app)
    barrier = Barrier(2)

    class Model:
        def decide(self, context):
            if "role" in context:
                assert context["memories"] == [] and "recent_turns" not in context
                assert set(context["tools"]) == {"sample.inbox"}
                barrier.wait(5)
                return Decision(kind="finish", answer=context["role"] + " completed assessment"), 13
            if not context["plan"]:
                return Decision(
                    kind="plan", plan=[PlanStep(objective="Research"), PlanStep(objective="Analyze")]
                ), 0
            if not context["steps"]:
                return Decision(
                    kind="delegate",
                    delegates=[
                        DelegateTask(
                            objective="Research plausible options",
                            role="researcher",
                            tools=["sample.inbox"],
                            step=0,
                        ),
                        DelegateTask(
                            objective="Analyze tradeoffs independently",
                            role="analyst",
                            tools=["sample.inbox"],
                            step=1,
                        ),
                    ],
                ), 0
            assert {item["result"]["role"] for item in context["steps"]} == {"researcher", "analyst"}
            return Decision(kind="finish", answer="Combined both assessments"), 0

    run_id = submit(client, "Research and analyze independently")
    Worker(engine, model=Model()).tick()
    result = get(client, run_id)["run"]
    assert result["result"] == "Combined both assessments" and result["tokens"] == 26


def test_transient_reads_retry_at_most_three_worker_attempts(workspace, monkeypatch):
    import httpx

    engine, app = workspace
    client = account(app)
    router = ToolRouter(engine)
    attempts = []

    def unavailable(owner, action):
        attempts.append(action["tool"])
        raise httpx.ReadTimeout("fixture timeout")

    monkeypatch.setattr(router, "execute", unavailable)
    run_id = submit(client, "Save inbox digest")
    worker = Worker(engine, router=router)
    for _ in range(3):
        assert worker.tick()
        with transaction(engine) as conn:
            conn.execute(update(runs).where(runs.c.id == run_id).values(available=now() - 1))
    assert not worker.tick()
    result = get(client, run_id)
    assert attempts == ["sample.inbox"] * 3
    assert result["run"]["state"] == "failed"
    retries = [item["detail"] for item in result["events"] if item["kind"] == "retry_scheduled"]
    assert [r["delay_seconds"] for r in retries] == [2, 4]
    assert [r["next_attempt"] for r in retries] == [2, 3]
    assert all(r["reason"] == "Request timed out" and r["retry_at"] for r in retries)
    assert "fixture timeout" not in str(result["events"])


def test_interrupted_delegates_keep_reservations_without_replay(workspace):
    engine, app = workspace
    client = account(app)

    class Model:
        def decide(self, context):
            assert "role" not in context
            if not context["plan"]:
                return Decision(
                    kind="plan", plan=[PlanStep(objective="Research"), PlanStep(objective="Analyze")]
                ), 0
            if context["failures"]:
                return Decision(kind="finish", answer="Cannot confirm delegated results"), 0
            return Decision(
                kind="delegate",
                delegates=[
                    DelegateTask(objective="Research an option", role="researcher", step=0),
                    DelegateTask(objective="Analyze an option", role="analyst", step=1),
                ],
            ), 0

    run_id = submit(client, "Research and analyze independently")
    worker = Worker(engine, model=Model())
    lease = claim(engine)
    assert worker.advance(lease)
    assert worker.advance(lease)
    with transaction(engine) as conn:
        cp = conn.execute(select(runs.c.checkpoint).where(runs.c.id == run_id)).scalar_one()
        cp["parallel"]["started"] = True
        conn.execute(update(runs).where(runs.c.id == run_id).values(checkpoint=cp, lease_until=now() - 1))
    assert worker.tick()
    result = get(client, run_id)
    assert result["run"]["tokens"] == 14000
    assert result["run"]["state"] == "failed"
    assert sum(event["kind"] == "tool_failed" for event in result["events"]) == 2


def test_chat_history_and_model_scope(workspace):
    engine, app = workspace
    client, other = account(app), account(app, "private@example.test")
    assert client.get("/api/models").json() == ["demo"]
    assert client.post("/api/runs", json={"prompt": "hi", "model": "unknown"}).status_code == 422
    first = submit(client, "hello")
    Worker(engine).tick()
    second = client.post("/api/runs", json={"prompt": "again", "parent_id": first, "model": "demo"}).json()[
        "id"
    ]
    assert [r["id"] for r in client.get("/api/chats").json()] == [second]
    assert client.get("/api/chats").json()[0]["model"] == "demo"
    assert [r["id"] for r in client.get("/api/chats/" + second).json()] == [first]
    assert other.get("/api/chats/" + second).status_code == 404


def test_stream_only_answer(monkeypatch):
    import json
    from contextlib import contextmanager

    @contextmanager
    def stream(*args, **kwargs):
        assert kwargs["json"]["stream"]

        class Response:
            def raise_for_status(self):
                pass

            def iter_lines(self):
                for part in ['{"kind":"finish","answer":"hello', ' world"}']:
                    choice = {
                        "delta": {"content": part},
                        "finish_reason": "stop" if part.endswith("}") else None,
                    }
                    yield "data: " + json.dumps({"choices": [choice]})
                yield 'data: {"choices":[],"usage":{"total_tokens":42}}'
                yield "data: [DONE]"

        yield Response()

    monkeypatch.setattr("relay.model.httpx.stream", stream)
    monkeypatch.setenv("RELAY_MODEL_API_KEY", "fixture")
    model = CompatibleModel()
    parts = []
    model.on_text = parts.append
    decision, tokens = model.decide({})
    assert parts == ["hello", "hello world"]
    assert tokens == 42 and decision.answer == parts[-1]


def test_usage_by_model_and_owner(workspace):
    from relay.store import emit

    engine, app = workspace
    client, other = account(app), account(app, "quota@example.test")
    identifier = submit(client, "test")
    with transaction(engine) as conn:
        owner = conn.execute(select(runs.c.owner).where(runs.c.id == identifier)).scalar_one()
        for kind, tokens in [("model_request", 0), ("model_input", 97), ("model_limited", 0)]:
            emit(conn, owner, identifier, kind, model="example", tokens=tokens)
    stats = client.get("/api/usage?model=example").json()
    assert stats["daily"] == stats["requests"] == 1
    assert stats["tokens"] == 97 and stats["limited"]
    assert other.get("/api/usage?model=example").json()["daily"] == 0
    assert client.get("/api/usage?model=other").json()["daily"] == 0


def test_web_search_scope_and_sources(workspace, monkeypatch):
    from contextlib import contextmanager

    import httpx

    engine, app = workspace
    monkeypatch.setenv("RELAY_MODEL_MODE", "compatible")
    router = ToolRouter(engine)
    assert "web.search" in router.catalog([], "manual")
    assert "web.search" not in router.catalog([], "schedule")
    definition = router.discover("web.search")
    with pytest.raises(ToolError):
        router.prepare("u", "web.search", {"query": "x", "url": "http://localhost"}, definition)

    @contextmanager
    def feed(method, url, **kwargs):
        assert url == "https://news.google.com/rss/search"
        yield httpx.Response(
            200,
            request=httpx.Request(method, url),
            content=b"""<rss><channel>
        <item><title>bad</title><link>javascript:bad</link></item>
        <item><title>headline</title><link>https://example.org/1</link></item></channel></rss>""",
        )

    monkeypatch.setattr("relay.tools.httpx.stream", feed)
    action = router.prepare("u", "web.search", {"query": "headline", "news": True}, definition)
    results = router.execute("u", action)["results"]
    assert len(results) == 1 and results[0]["title"] == "headline"


def test_orca_model_isolation(monkeypatch):
    from relay import providers
    from relay.model import ORCA_MODELS, available_models

    monkeypatch.setattr(providers, "listing", lambda name: (providers.PROVIDERS[name].models, True))
    monkeypatch.setenv("RELAY_MODEL_MODE", "compatible")
    monkeypatch.setenv("RELAY_MODEL_API_KEY", "primary")
    monkeypatch.setenv("RELAY_MODEL_BASE_URL", "https://example.test")
    monkeypatch.setenv("ORCAROUTER_API_KEY", "secondary")
    m = CompatibleModel()
    assert set(ORCA_MODELS).issubset(available_models())
    m.select_model(ORCA_MODELS[0])
    assert m.key == "secondary" and m.base == "https://api.orcarouter.ai/v1"
    assert CompatibleModel().key == "primary"
    monkeypatch.delenv("ORCAROUTER_API_KEY")
    with pytest.raises(ToolError):
        CompatibleModel().select_model(ORCA_MODELS[0])


def test_direct_followup_tool_call_discovers_after_search(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    monkeypatch.setenv("RELAY_MODEL_MODE", "compatible")
    monkeypatch.setattr("relay.tools.web_search", lambda *args, **kwargs: {"results": []})
    router = ToolRouter(engine)
    monkeypatch.setattr(router, "demo", True)
    catalog = router.catalog
    monkeypatch.setattr(
        router, "catalog", lambda *args, **kwargs: {**catalog(*args, **kwargs), "web.search": "Search"}
    )

    class Followup:
        def decide(self, context):
            if not context["steps"]:
                return Decision(kind="call", tool="web.search", arguments={"query": "Nexus"}), 0
            return Decision(
                kind="call",
                tool="workspace.artifact",
                arguments={"title": "Research", "text": "Evidence pending"},
            ), 0

    model = Followup()
    decide = model.decide
    model.decide = lambda context: (
        (Decision(kind="finish", answer="Done"), 0) if len(context["steps"]) == 2 else decide(context)
    )
    run = submit(client, "Search then save")
    Worker(engine, model=model, router=router).tick()
    result = get(client, run)
    assert result["run"]["state"] == "completed", result["run"]
