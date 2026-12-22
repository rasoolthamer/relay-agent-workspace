import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from relay.db import connections, now, runs, schedules, transaction, uid
from relay.model import Decision
from relay.tools import ToolRouter
from relay.worker import Worker, claim

HEADERS = {"X-Relay-Request": "1"}


def account(app, email="one@example.test"):
    client = TestClient(app, headers=HEADERS)
    result = client.post("/api/auth/register", json={"email": email, "password": "long-test-password"})
    assert result.status_code == 201
    return client


def submit(client, prompt, key=None):
    result = client.post(
        "/api/runs", json={"prompt": prompt}, headers={"Idempotency-Key": key} if key else {}
    )
    assert result.status_code == 202, result.text
    return result.json()["id"]


def get(client, identifier):
    response = client.get("/api/runs/" + identifier)
    assert response.status_code == 200
    return response.json()


def test_two_step_discovery_sse_and_tenant_isolation(workspace):
    engine, app = workspace
    unauth = TestClient(app)
    assert unauth.get("/api/runs").status_code == 401
    assert unauth.post("/api/auth/register", json={}).status_code == 403
    alice, bob = account(app), account(app, "two@example.test")
    run = submit(alice, "Save inbox digest", "digest")
    assert submit(alice, "Save inbox digest", "digest") == run
    assert (
        alice.post(
            "/api/runs", json={"prompt": "Different"}, headers={"Idempotency-Key": "digest"}
        ).status_code
        == 409
    )
    Worker(engine).tick()
    snapshot = get(alice, run)
    assert snapshot["run"]["state"] == "completed"
    assert [
        event["detail"]["tool"] for event in snapshot["events"] if event["kind"] == "tool_discovered"
    ] == [
        "sample.inbox",
        "workspace.artifact",
    ]
    assert "Design review" in alice.get("/api/artifacts").json()[0]["text"]
    with alice.stream("GET", f"/api/runs/{run}/stream") as stream:
        assert stream.status_code == 200
        assert any("tool_succeeded" in line for line in stream.iter_lines())
    assert bob.get("/api/runs/" + run).status_code == 404
    assert bob.get("/api/runs/" + run + "/stream").status_code == 404
    assert bob.post(f"/api/runs/{run}/cancel").status_code == 404
    assert bob.get("/api/artifacts").json() == []


def test_approval_pause_restart_and_single_consumption(workspace):
    engine, app = workspace
    client, stranger = account(app), account(app, "other@example.test")
    run = submit(client, "Simulate sending: Hello.")
    Worker(engine).tick()
    assert get(client, run)["run"]["state"] == "waiting_approval"
    assert client.get("/api/artifacts").json() == []
    approval = client.get("/api/approvals").json()[0]
    assert approval["action"]["arguments"]["text"] == "Hello."
    path = "/api/approvals/" + approval["id"]
    assert stranger.post(path, json={"approve": True}).status_code == 404
    assert client.post(path, json={"approve": True}).status_code == 200
    assert client.post(path, json={"approve": True}).status_code == 409
    worker = Worker(engine)
    assert worker.tick()
    assert not worker.tick()
    assert get(client, run)["run"]["state"] == "completed"
    artifacts = client.get("/api/artifacts").json()
    assert len(artifacts) == 1 and artifacts[0]["text"] == "Hello."
    assert client.get("/api/approvals").json()[0]["state"] == "consumed"


def test_approval_fingerprint_rejects_checkpoint_tampering(workspace):
    engine, app = workspace
    client = account(app)
    identifier = submit(client, "Simulate sending: original")
    Worker(engine).tick()
    approval = client.get("/api/approvals").json()[0]
    assert client.post("/api/approvals/" + approval["id"], json={"approve": True}).status_code == 200
    with transaction(engine) as conn:
        cp = conn.execute(select(runs.c.checkpoint).where(runs.c.id == identifier)).scalar_one()
        cp["pending"]["action"]["arguments"]["text"] = "altered"
        conn.execute(update(runs).where(runs.c.id == identifier).values(checkpoint=cp))
    Worker(engine).tick()
    assert get(client, identifier)["run"]["state"] == "failed"
    assert client.get("/api/artifacts").json() == []


def test_reclaim_persisted_tool_checkpoint(workspace):
    engine, app = workspace
    client = account(app)
    identifier = submit(client, "Save inbox digest")
    job = claim(engine)
    worker = Worker(engine)
    assert worker.advance(job)  # Persist the plan.
    assert worker.advance(job)  # Discover the first tool.
    assert worker.advance(job)  # Commit its result.
    with transaction(engine) as conn:
        conn.execute(update(runs).where(runs.c.id == identifier).values(lease_until=now() - 1))
    assert not worker.advance(job)
    Worker(engine).tick()
    snapshot = get(client, identifier)
    assert snapshot["run"]["state"] == "completed"
    kinds = [e["kind"] for e in snapshot["events"]]
    assert "resumed" in kinds
    assert [e["detail"]["tool"] for e in snapshot["events"] if e["kind"] == "tool_succeeded"] == [
        "sample.inbox",
        "workspace.artifact",
    ]


def test_ambiguous_send_is_never_replayed(workspace):
    engine, app = workspace
    client = account(app)
    identifier = submit(client, "Any request")
    job = claim(engine)
    with transaction(engine) as conn:
        cp = conn.execute(select(runs.c.checkpoint).where(runs.c.id == identifier)).scalar_one()
        cp["external_inflight"] = True
        conn.execute(update(runs).where(runs.c.id == identifier).values(lease_until=now() - 1, checkpoint=cp))
    assert claim(engine) is None
    assert Worker(engine).tick() is False
    result = get(client, identifier)["run"]
    assert result["state"] == "failed" and "uncertain" in result["error"]
    assert not Worker(engine).advance(job)


def test_memory_is_opt_in_retrievable_deletable_and_scoped(workspace):
    engine, app = workspace
    alice, bob = account(app), account(app, "two@example.test")
    message = {"text": "I prefer short meeting notes."}
    first = alice.post("/api/memories", json=message).json()["id"]
    assert alice.post("/api/memories", json=message).json()["id"] == first
    assert alice.post("/api/memories", json={"text": "password: abc123"}).status_code == 422
    run = submit(alice, "Recall preferences about meeting notes")
    other = submit(bob, "Recall preferences about meeting notes")
    worker = Worker(engine)
    worker.tick()
    worker.tick()
    assert "short meeting notes" in get(alice, run)["run"]["result"]
    assert "No matching" in get(bob, other)["run"]["result"]
    assert bob.delete("/api/memories/" + first).status_code == 404
    assert alice.delete("/api/memories/" + first).status_code == 200
    assert alice.get("/api/memories").json() == []


def test_cron_runs_without_browser_and_enforces_scope(workspace):
    engine, app = workspace
    client = account(app)
    payload = {
        "prompt": "Save inbox digest",
        "cron": "* * * * *",
        "scope": ["sample.inbox", "workspace.artifact"],
    }
    response = client.post("/api/schedules", json=payload)
    assert response.status_code == 201
    assert client.post("/api/schedules", json=payload | {"scope": ["sample.outbox"]}).status_code == 422
    identifier = response.json()["id"]
    for _ in range(2):
        with transaction(engine) as conn:
            conn.execute(update(schedules).where(schedules.c.id == identifier).values(next_at=now() - 1))
        assert Worker(engine).tick()
        assert not Worker(engine).tick()
    assert [run["origin"] for run in client.get("/api/runs").json()] == ["schedule", "schedule"]
    assert len(client.get("/api/artifacts").json()) == 2


def test_cancellation_and_reported_tool_failure(workspace):
    engine, app = workspace
    client = account(app)
    cancelled = submit(client, "Save inbox digest")
    assert client.post(f"/api/runs/{cancelled}/cancel").status_code == 200
    failed = submit(client, "Test tool failure")
    assert Worker(engine).tick()
    assert get(client, cancelled)["run"]["state"] == "cancelled"
    failure = get(client, failed)
    assert failure["run"]["state"] == "failed"
    assert failure["run"]["result"] is None
    assert "tool_succeeded" not in {item["kind"] for item in failure["events"]}


def test_webhook_authentication_and_duplicate_suppression(workspace, monkeypatch):
    engine, app = workspace
    monkeypatch.setenv("RELAY_WEBHOOK_SECRET", "test-only-value")
    client = account(app)
    owner = client.get("/api/me").json()["id"]
    assert (
        client.post(
            "/api/triggers", json={"topic": "review.ready", "prompt": "Recall preferences"}
        ).status_code
        == 201
    )
    content = json.dumps({"owner": owner, "topic": "review.ready", "id": "delivery1"}).encode()
    timestamp = str(int(time.time()))
    signature = hmac.new(b"test-only-value", timestamp.encode() + b"." + content, hashlib.sha256).hexdigest()
    path = "/api/events/ingest"
    assert client.post(path, content=content, headers={"X-Relay-Timestamp": timestamp}).status_code == 401
    headers = {"X-Relay-Timestamp": timestamp, "X-Relay-Signature": signature}
    first = client.post(path, content=content, headers=headers)
    second = client.post(path, content=content, headers=headers)
    assert first.status_code == second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    Worker(engine).tick()
    assert len(client.get("/api/runs").json()) == 1


def test_mock_composio_contract_and_connected_productivity_run(workspace, monkeypatch):
    engine, app = workspace
    alice, bob = account(app), account(app, "other@example.test")
    owner = alice.get("/api/me").json()["id"]
    with transaction(engine) as conn:
        conn.execute(connections.insert().values(id=uid(), owner=owner, app="gmail", account="ca_demo"))
    router = ToolRouter(engine)
    seen = []

    def fixture(method, path, payload=None):
        seen.append((method, path, payload))
        if path == "/connected_accounts/ca_demo":
            return {"status": "ACTIVE", "user_id": owner, "toolkit": {"slug": "gmail"}}
        if method == "GET":
            return {
                "slug": "GMAIL_FETCH_EMAILS",
                "version": "20261001_00",
                "input_parameters": {"query": {"type": "string", "required": True}},
            }
        return {"successful": True, "data": {"messages": [{"subject": "Planning notes"}]}}

    monkeypatch.setattr(router, "request", fixture)

    class Model:
        def decide(self, context):
            if not context["steps"] and not context["selected"]:
                return Decision(kind="discover", tool="GMAIL_FETCH_EMAILS"), 200
            if not context["steps"]:
                return Decision(kind="call", tool="GMAIL_FETCH_EMAILS", arguments={"query": "Planning"}), 200
            return Decision(kind="finish", answer="Found planning notes."), 200

    one = submit(alice, "Find my planning notes")
    two = submit(bob, "Find my planning notes")
    worker = Worker(engine, model=Model(), router=router)
    worker.tick()
    worker.tick()
    assert get(alice, one)["run"]["state"] == "completed"
    assert get(bob, two)["run"]["state"] == "failed"
    calls = [payload for method, _, payload in seen if method == "POST"]
    assert calls == [
        {
            "arguments": {"query": "Planning"},
            "connected_account_id": "ca_demo",
            "user_id": owner,
            "version": "20261001_00",
        }
    ]


def test_signout_login_export_and_delete(workspace):
    _, app = workspace
    client = account(app)
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/me").status_code == 401
    assert (
        client.post(
            "/api/auth/login", json={"email": "one@example.test", "password": "wrong-password"}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/auth/login", json={"email": "one@example.test", "password": "long-test-password"}
        ).status_code
        == 200
    )
    submit(client, "Save inbox digest")
    output = client.get("/api/export").json()
    assert len(output["records"]["runs"]) == 1
    assert "password" not in output["account"]
    assert client.delete("/api/me").status_code == 200
    assert client.get("/api/me").status_code == 401
    assert (
        client.post(
            "/api/auth/login", json={"email": "one@example.test", "password": "long-test-password"}
        ).status_code
        == 401
    )


def test_follow_up_reuses_only_same_workspace_confirmed_history(workspace):
    engine, app = workspace
    alice, bob = account(app), account(app, "two@example.test")
    first = submit(alice, "Save inbox digest")
    worker = Worker(engine)
    worker.tick()
    payload = {"prompt": "Follow up on that", "parent_id": first}
    assert bob.post("/api/runs", json=payload).status_code == 404
    second = alice.post("/api/runs", json=payload)
    assert second.status_code == 202

    class HistoryModel:
        def decide(self, context):
            assert len(context["recent_turns"]) == 1
            assert context["recent_turns"][0]["request"] == "Save inbox digest"
            assert "Saved" in context["recent_turns"][0]["answer"]
            return Decision(kind="finish", answer="I found the earlier digest."), 0

    Worker(engine, model=HistoryModel()).tick()
    assert "earlier digest" in get(alice, second.json()["id"])["run"]["result"]


def test_workers_compete_for_only_one_lease(workspace):
    from concurrent.futures import ThreadPoolExecutor

    engine, app = workspace
    client = account(app)
    identifier = submit(client, "Save inbox digest")
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [job for job in pool.map(lambda _: claim(engine), range(4)) if job]
    assert len(jobs) == 1 and jobs[0][1] == identifier
    Worker(engine).process(jobs[0])
    assert len(client.get("/api/artifacts").json()) == 1


def demo_cases():
    from pathlib import Path

    dataset = Path(__file__).resolve().parents[2] / "evals" / "cases.jsonl"
    for line in dataset.read_text(encoding="utf-8").splitlines():
        case = json.loads(line)
        if case["mode"] == "demo":
            yield pytest.param(case, id=case["id"])


@pytest.mark.parametrize("case", list(demo_cases()))
def test_reference_evaluation_cases(workspace, case):
    engine, app = workspace
    client = account(app)
    if case.get("memory"):
        assert client.post("/api/memories", json={"text": case["memory"]}).status_code == 201
    identifier = submit(client, case["prompt"])
    Worker(engine).tick()
    snapshot = get(client, identifier)
    run = snapshot["run"]
    assert run["state"] == case["state"]
    assert [
        event["detail"]["tool"] for event in snapshot["events"] if event["kind"] == "tool_succeeded"
    ] == case["expected_tools"]
    if "result_contains" in case:
        assert case["result_contains"] in (run["result"] or run["error"])


def test_explicit_agent_memory_records_provenance(workspace):
    engine, app = workspace
    client = account(app)
    identifier = submit(client, "Remember: I prefer punchy meeting summaries.")
    Worker(engine).tick()
    assert get(client, identifier)["run"]["state"] == "completed"
    memory = client.get("/api/memories").json()[0]
    assert memory["source"] == "run:" + identifier
    assert memory["text"] == "I prefer punchy meeting summaries."


def test_plan_prevents_false_completion(workspace):
    from relay.model import PlanStep

    engine, app = workspace
    client = account(app)
    identifier = submit(client, "Save a digest with a plan.")

    class PrematureModel:
        def decide(self, context):
            if not context["plan"]:
                return Decision(kind="plan", plan=[PlanStep(objective="Read the sample inbox")]), 0
            return Decision(kind="finish", answer="I read the inbox."), 0

    Worker(engine, model=PrematureModel()).tick()
    run = get(client, identifier)["run"]
    assert run["state"] == "failed" and run["result"] is None
    assert "unverified plan steps" in run["error"]


def test_untrusted_provider_schema_cannot_resolve_remote_references(workspace, monkeypatch):
    from relay.tools import ToolError

    engine, _ = workspace
    router = ToolRouter(engine)
    monkeypatch.setattr(
        router,
        "request",
        lambda *args: {
            "slug": "GMAIL_FETCH_EMAILS",
            "version": "latest",
            "input_parameters": {
                "type": "object",
                "properties": {"query": {"$ref": "https://example.test/schema"}},
            },
        },
    )
    with pytest.raises(ToolError, match="unsupported reference"):
        router.discover("GMAIL_FETCH_EMAILS")


def test_file_step_requires_all_outputs_and_recovers_early_finish(workspace):
    from relay.model import PlanStep

    engine, app = workspace
    client = account(app)
    identifier = submit(client, "Save files:\n- a.txt\n- b.txt")

    class Writer:
        def decide(self, context):
            if not context["plan"]:
                return Decision(kind="plan", plan=[PlanStep(objective="Save a.txt and b.txt")]), 0
            if not context["failures"]:
                return Decision(kind="finish", answer="done"), 0
            n = len(context["artifact_references"])
            if n == 2:
                assert context["completed_plan_steps"] == [0]
                return Decision(kind="finish", answer="Both saved."), 0
            assert context["ready_steps"] == [0]
            return Decision(
                kind="call",
                tool="workspace.artifact",
                step=0,
                arguments={"title": ["a.txt", "b.txt"][n], "text": "sample"},
            ), 0

    Worker(engine, model=Writer()).tick()
    run = get(client, identifier)["run"]
    assert run["state"] == "completed", run["error"]


def test_invalid_delivery_retry_preserves_reads_and_bounds_new_work():
    import pytest

    from relay.harness import reset_invalid_delivery, validate_steps
    from relay.tools import ToolError

    cp = dict(
        forked_from="parent",
        steps=[{"tool": "web.search"}],
        completed_plan_steps=[0],
        plan=[{"objective": "Make report.pdf"}],
    )
    reset_invalid_delivery(cp, "- report.pdf")
    assert cp["steps"] and not cp.get("plan") and not cp.get("completed_plan_steps")
    validate_steps(cp, [None], maximum=1)
    cp["steps"].append({"tool": "workspace.artifact"})
    with pytest.raises(ToolError, match="limit"):
        validate_steps(cp, [None], maximum=1)


def test_delivery_context_keeps_originals_and_prioritizes_data():
    from relay.harness import delivery_context, size

    prompt = "Make:\n- overview.pdf\n- items.json\n- results.xlsx"
    context = dict(
        prompt=prompt,
        tools={"workspace.artifact": "save"},
        failures=[],
        recent_turns=[],
        evidence=[dict(id="S1", url="https://example.org", passage="p" * 4000)],
    )
    cp = {"artifact_refs": []}
    view = delivery_context(context, cp, "", 1400)
    assert view["next_file"] == "items.json"
    cp["artifact_refs"].append({"title": "items.json"})
    view = delivery_context(context, cp, "a" * 9000, 1400)
    assert size(view) <= 1400 and view["prompt"] == prompt
    assert view["next_file"] == "overview.pdf" and view["saved"] == ["items.json"]
    assert len(context["evidence"][0]["passage"]) == 4000
    assert "models.search" not in view["tools"]


def test_publisher_search_rejects_urls_and_is_read_only(workspace, monkeypatch):
    import pytest

    from relay.tools import ToolError, ToolRouter

    engine, _ = workspace
    router = ToolRouter(engine)
    assert router.read_only("person", "models.search")
    definition = router.discover("models.search")
    with pytest.raises(ToolError):
        router.prepare("person", "models.search", {"authors": ["https://example.org"]}, definition)


def test_stream_renews_owned_lease(workspace, monkeypatch):
    from types import SimpleNamespace
    from sqlalchemy import select
    import relay.worker as runtime

    engine, app = workspace
    identifier = submit(account(app), "Test stream")
    job = claim(engine)
    with transaction(engine) as conn:
        conn.execute(update(runs).where(runs.c.id == identifier).values(lease_until=now() + 10))
    worker = Worker(engine)
    worker.model = SimpleNamespace(model="local", select_model=lambda _: None)
    clock = [10.0]
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    adapter = worker.metered_model(job, {})
    clock[0] += 60
    adapter.guard()
    with transaction(engine) as conn:
        assert conn.scalar(select(runs.c.lease_until).where(runs.c.id == identifier)) > now() + 100
