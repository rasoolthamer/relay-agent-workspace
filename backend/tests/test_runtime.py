import pytest
from sqlalchemy import select, update
from test_workspace import account, get, submit

from relay.db import now, runs, transaction
from relay.model import Decision
from relay.runtime import check
from relay.tools import ToolError, ToolRouter
from relay.worker import Worker, claim


class Sequence:
    def __init__(self, *items):
        self.items = iter(items)

    def decide(self, context):
        return next(self.items), 1


def test_pause_cancel_fences_and_clarification(workspace):
    engine, app = workspace
    client, other = account(app), account(app, "another@example.test")
    rid = submit(client, "hello")
    url = f"/api/runs/{rid}/control"
    worker = Worker(
        engine, Sequence(Decision(kind="clarify", answer="Language?"), Decision(kind="finish", answer="Hi"))
    )
    job = claim(engine)
    assert other.post(url, json={"operation": "pause"}).status_code == 404
    assert client.post(url, json={"operation": "pause"}).is_success
    assert not worker.advance(job)
    assert client.post(url, json={"operation": "resume"}).is_success
    worker.tick()
    assert get(client, rid)["run"]["runtime"]["question"] == "Language?"
    assert client.post(url, json={"operation": "resume"}).status_code == 409
    assert client.post(url, json={"operation": "resume", "answer": "English"}).is_success
    worker.tick()
    assert get(client, rid)["run"]["result"] == "Hi"
    assert client.post(url, json={"operation": "resume"}).status_code == 409
    with pytest.raises(ToolError):
        check("completed", "running")


def test_repeated_search_corrects_bad_schema_and_resumes(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    monkeypatch.setenv("RELAY_MODEL_MODE", "compatible")
    seen = []

    def search(query, **kwargs):
        seen.append(query)
        return {"results": [{"title": query, "url": "https://example.org/" + query}]}

    monkeypatch.setattr("relay.tools.web_search", search)
    rid = submit(client, "search twice")
    model = Sequence(
        Decision(kind="call", tool="web_search", arguments={"query": "one"}),
        Decision(kind="call", tool="search_web", arguments={"q": "two"}),
        Decision(kind="call", tool="google_search", arguments={"query": "two"}),
        Decision(kind="finish", answer="Done"),
    )
    worker = Worker(engine, model)
    job = claim(engine)
    assert worker.advance(job)
    with transaction(engine) as conn:
        conn.execute(update(runs).where(runs.c.id == rid).values(lease_until=now() - 1))
    Worker(engine, model).tick()
    data = get(client, rid)
    assert data["run"]["state"] == "completed" and seen == ["one", "two"]
    assert data["run"]["runtime"]["discoveries"] == ["web.search"]
    assert any(event["kind"] == "tool_rejected" for event in data["events"])
    assert (
        len(
            {
                event["detail"]["invocation_id"]
                for event in data["events"]
                if event["kind"] == "tool_succeeded"
            }
        )
        == 2
    )


def test_subagent_direct_read(workspace):
    engine, _ = workspace
    worker = Worker(
        engine,
        Sequence(
            Decision(kind="call", tool="sample.inbox", arguments={"query": ""}),
            Decision(kind="finish", answer="Done"),
        ),
    )
    child = worker.delegation.run(
        "test",
        dict(role="analyst", objective="lookup", tokens=8000, tools=["sample.inbox"]),
        {"sample.inbox": "read"},
    )
    assert child["evidence"][0]["tool"] == "sample.inbox"


def test_unknown_never_executed(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    rid = submit(client, "unsupported")
    router = ToolRouter(engine)
    monkeypatch.setattr(router, "execute", lambda *a: pytest.fail("untrusted action"))
    Worker(engine, Sequence(*[Decision(kind="call", tool="unknown")] * 3), router).tick()
    assert get(client, rid)["run"]["state"] == "failed"


def test_dag_priority_and_cycle():
    from relay.harness import revise_plan
    from relay.model import PlanStep

    cp = {}
    revise_plan(
        cp,
        Decision(
            kind="plan",
            plan=[
                PlanStep(objective="last", depends_on=[1]),
                PlanStep(objective="first", priority=9),
                PlanStep(objective="other"),
            ],
        ),
    )
    assert cp["order"] == [1, 2, 0]
    with pytest.raises(ToolError, match="Circular"):
        revise_plan(
            cp,
            Decision(
                kind="plan",
                plan=[PlanStep(objective="a", depends_on=[1]), PlanStep(objective="b", depends_on=[0])],
            ),
        )


def test_closed_fallback_and_timeout(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    rid = submit(client, "hello")
    job = claim(engine)
    with transaction(engine) as conn:
        cp = conn.execute(select(runs.c.checkpoint).where(runs.c.id == rid)).scalar_one()
        cp["deadline"] = now() - 1
        conn.execute(update(runs).where(runs.c.id == rid).values(checkpoint=cp))
    assert not Worker(engine).advance(job)
    assert get(client, rid)["run"]["state"] == "timed_out"
    monkeypatch.setenv("RELAY_MODEL_FALLBACKS", '{"gemini":"kilo::kilo-auto/free"}')
    with pytest.raises(ValueError):
        Worker(engine)


def test_expire_approval(workspace):
    from relay.db import approvals

    engine, app = workspace
    client = account(app)
    rid = submit(client, "Simulate sending: Hi")
    Worker(engine).tick()
    aid = client.get("/api/approvals").json()[0]["id"]
    with transaction(engine) as conn:
        conn.execute(update(approvals).values(created=0))
    assert client.post("/api/approvals/" + aid, json={"approve": True}).status_code == 409
    assert get(client, rid)["run"]["state"] == "timed_out"
    assert not client.get("/api/artifacts").json()


def test_deliverables(workspace):
    from hashlib import sha256

    from relay.db import files

    engine, app = workspace
    client, other = account(app), account(app, "second@example.test")
    rid = submit(client, "Make a presentation and report")
    Worker(
        engine,
        Sequence(
            *(
                Decision(
                    kind="call",
                    tool="workspace.artifact",
                    arguments={"title": "result." + ext, "text": "# Relay\nTests passed"},
                )
                for ext in ["pptx", "docx"]
            ),
            Decision(kind="finish", answer="Done"),
        ),
    ).tick()
    assert get(client, rid)["run"]["state"] == "completed"
    items = client.get("/api/artifacts").json()
    assert {item["format"] for item in items} == {"pptx", "docx"}
    for item in items:
        url = "/api/artifacts/" + item["id"] + "/download"
        assert other.get(url).status_code == 404
        payload = client.get(url).content
        assert payload.startswith(b"PK") and sha256(payload).hexdigest() == item["sha256"]
    with transaction(engine) as conn:
        conn.execute(update(files).values(payload=b"wrong"))
    assert client.get(url).status_code == 409


@pytest.mark.parametrize("fmt", ["csv", "json", "xlsx", "pdf", "png", "md", "py"])
def test_real_file_formats(fmt):
    from relay.exports import render

    data = render(fmt, {"json": "[1]", "pdf": "Relay \u0645\u0631\u062d\u0628\u0627"}.get(fmt, "=2+2,hello"))
    assert data
    if fmt == "csv":
        assert data.decode("utf-8-sig").startswith("'=")
    if fmt == "xlsx":
        from io import BytesIO

        from openpyxl import load_workbook

        assert load_workbook(BytesIO(data)).active["A1"].data_type == "s"
    if fmt == "pdf":
        assert data.startswith(b"%PDF")
    if fmt == "json":
        with pytest.raises(ValueError):
            render(fmt, "NaN")


def test_evidence_skill_and_dedup():
    from relay.skills import REGISTRY, select_skills
    from relay.verification import collect, verify

    cp = {"skills": ["deep-research"]}
    assert len(REGISTRY) == 7
    assert not select_skills("deep research", {})
    assert select_skills("deep research", dict.fromkeys(["mcp.nexus.web_search", "mcp.nexus.web_extract"]))
    row = {"title": "A", "url": "https://example.org/page?utm_source=abc"}
    assert (
        len(
            collect(
                cp,
                "mcp.nexus.web_search",
                {"structured_content": {"sources": [row, row, {"url": "javascript:alert(1)"}]}},
            )
        )
        == 1
    )
    collect(
        cp,
        "mcp.nexus.web_extract",
        {"structured_content": {"url": "https://example.org/page", "content": "Supported."}},
    )
    assert cp["evidence"][0]["extracted"]
    assert verify(cp, "a [S2]") and verify(cp, "a")
    assert not verify(cp, "a [S1]")


def test_repair_rejects_invented_evidence(workspace):
    engine, app = workspace
    client = account(app)
    rid = submit(client, "hi")
    Worker(
        engine,
        Sequence(
            *(Decision(kind="finish", answer=s) for s in ["Fact [S9]", "Created the report", "No source."])
        ),
    ).tick()
    snap = get(client, rid)
    assert snap["run"]["result"] == "No source."
    assert sum(e["kind"] == "verification_failed" for e in snap["events"]) == 2


def test_metrics_are_per_owner(workspace):
    engine, app = workspace
    first, second = account(app), account(app, "secure@example.test")
    submit(first, "Save inbox digest")
    Worker(engine).tick()
    result = first.get("/api/metrics").json()
    assert result["states"] == {"completed": 1}
    assert result["events"]["tool_succeeded"] == 2
    assert second.get("/api/metrics").json()["recent"]["runs"] == 0


def test_migration_round_trip(tmp_path, monkeypatch):
    import sqlite3

    from alembic import command
    from alembic.config import Config

    path = tmp_path / "upgrade.db"
    monkeypatch.setenv("DATABASE_URL", "sqlite:///" + path.as_posix())
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    command.downgrade(config, "0002_observations")
    command.upgrade(config, "head")
    db = sqlite3.connect(path)
    assert db.execute("pragma integrity_check").fetchone() == ("ok",)
    assert db.execute("select version_num from alembic_version").fetchone() == ("0003_files",)
    db.close()
    path.unlink()


def test_archive_contract(workspace):
    import io
    import os

    pytest.importorskip("boto3")
    from unittest.mock import patch

    from relay.archive import S3Archive
    from relay.db import files

    with patch.dict(
        os.environ, {"RELAY_ARCHIVE_ENDPOINT": "http://localhost", "RELAY_ARCHIVE_BUCKET": "test"}
    ):
        with pytest.raises(ToolError):
            S3Archive.from_env()
    engine, app = workspace
    client = account(app)
    submit(client, "Save inbox digest")
    Worker(engine).tick()
    with engine.connect() as conn:
        file = conn.execute(select(files)).mappings().one()
    key = f"relay/{file.owner}/{file.id}/v1"
    boto3 = pytest.importorskip("boto3")
    from botocore.stub import Stubber

    s3 = boto3.client("s3", aws_access_key_id="test", aws_secret_access_key="test", region_name="us-east-1")
    target = S3Archive(s3, "test-bucket")
    with Stubber(s3) as stub:
        args = {"Key": key, "Bucket": "test-bucket"}
        stub.add_response(
            "put_object",
            {},
            dict(
                **args,
                Body=file.payload,
                IfNoneMatch="*",
                ServerSideEncryption="AES256",
                Metadata={"sha256": file.sha256},
            ),
        )
        stub.add_response("get_object", {"Body": io.BytesIO(file.payload)}, args)
        with pytest.raises(ToolError):
            target.export(engine, "other", file.id)
        assert target.export(engine, file.owner, file.id) == key
        stub.assert_no_pending_responses()


def test_operator_profile_only_narrows_access(workspace):
    from relay.profile import AgentProfile

    engine, app = workspace
    client = account(app)
    profile = AgentProfile(
        name="Reader",
        tools=["sample.inbox", "workspace.artifact"],
        read_only=True,
        memory=False,
        delegation=False,
        token_limit=5000,
    )
    with pytest.raises(ToolError):
        profile.check_group("delegate")
    with pytest.raises(ValueError):
        AgentProfile(skills=["unknown"])

    class Reader:
        def decide(self, context):
            assert context["memories"] == [] and list(context["tools"]) == ["sample.inbox"]
            assert context["limits"]["remaining_tokens"] == 5000
            return Decision(kind="finish", answer="ok"), 1

    assert client.post("/api/memories", json={"text": "saved notes"}).is_success
    rid = submit(client, "saved notes")
    Worker(engine, Reader(), profile=profile).tick()
    assert get(client, rid)["run"]["runtime"]["agent"] == "Reader"


def test_research_review_and_attribution():
    from relay.verification import collect, link_claims, research_notes

    cp = {}
    for host, value in [("a", 20), ("b", 15)]:
        collect(
            cp,
            "mcp.nexus.web_extract",
            {
                "structured_content": {
                    "content": "background " * 70 + f"growth: {value}%",
                    "url": f"https://{host}.example/test",
                }
            },
            "growth",
        )
    review = research_notes("growth", cp["evidence"])
    assert review["possible_conflicts"] == ["growth"]
    assert review["gaps"] == []
    link_claims(cp, "Reported growth [S1]")
    assert cp["evidence"][0]["attributed_claims"] == ["Reported growth [S1]"]
    assert cp["evidence"][1]["attributed_claims"] == []


@pytest.mark.parametrize("content", ["", None, "   "])
def test_nexus_empty_extract_stays_unconfirmed(content, monkeypatch):
    router = ToolRouter(None)
    monkeypatch.setattr(
        router,
        "mcp_operation",
        lambda *args: {"structured_content": {"url": "https://example.org/", "content": content}},
    )
    with pytest.raises(ToolError, match="no usable passage"):
        router.execute("owner", {"tool": "mcp.nexus.web_extract", "arguments": {}})


@pytest.mark.parametrize("reason", ["length", None, "content_filter"])
def test_stream_recovery_after_answer(workspace, monkeypatch, reason):
    import json
    from contextlib import contextmanager

    import httpx

    from relay.model import CompatibleModel

    engine, app = workspace
    client = account(app)
    monkeypatch.setenv("RELAY_MODEL_API_KEY", "fixture")
    limits = []

    @contextmanager
    def stream(method, url, **kwargs):
        payload = kwargs["json"]
        limits.append(payload["max_completion_tokens"])
        if len(limits) == 1:
            decision = {"kind": "clarify", "answer": "What should the code do?"}
            stop = "stop"
        else:
            context = json.loads(payload["messages"][1]["content"])
            assert context["clarification"]["answer"] == "print hello"
            stop = reason if len(limits) == 2 else "stop"
            decision = (
                {
                    "kind": "call",
                    "tool": "workspace.artifact",
                    "arguments": {"title": "unsafe", "text": "never"},
                }
                if len(limits) == 2
                else {"kind": "finish", "answer": "print(123)"}
            )
        data = {
            "choices": [{"delta": {"content": json.dumps(decision)}, "finish_reason": stop}],
            "usage": {"total_tokens": 30},
        }
        yield httpx.Response(
            200, request=httpx.Request(method, url), text="data: " + json.dumps(data) + chr(10)
        )

    monkeypatch.setattr(httpx, "stream", stream)
    rid = submit(client, "Write Python")
    worker = Worker(engine, CompatibleModel())
    worker.tick()
    assert client.post(
        f"/api/runs/{rid}/control", json={"operation": "resume", "answer": "print hello"}
    ).is_success
    worker.tick()
    run = get(client, rid)["run"]
    assert not client.get("/api/artifacts").json()
    if reason == "content_filter":
        assert run["state"] == "failed" and len(limits) == 2
    else:
        assert run["result"] == "print(123)" and run["tokens"] == 90
        assert limits == [4096, 4096, 8192]


@pytest.mark.parametrize("exhausted", [False, True])
def test_switch_preserves_stream_and_charges(workspace, monkeypatch, exhausted):
    import json
    from contextlib import contextmanager

    import httpx

    from relay.model import CompatibleModel

    engine, app = workspace
    client = account(app)
    monkeypatch.setenv("RELAY_MODEL_API_KEY", "fixture")
    monkeypatch.setenv("RELAY_MODEL", "primary")
    monkeypatch.setattr("relay.api.validate_model", lambda name: True)
    monkeypatch.setattr(
        "relay.api.model_catalog",
        lambda: {
            "providers": [
                {"models": [{"available": True, "tier": "quota", "id": name} for name in ["second", "third"]]}
            ]
        },
    )
    body = {"prompt": "Write a story", "model": "primary", "backups": ["second", "third"]}
    assert client.post("/api/runs", json=body | {"backups": ["paid"]}).status_code == 422
    rid = client.post("/api/runs", json=body).json()["id"]
    seen = []

    @contextmanager
    def stream(method, url, **kwargs):
        payload = kwargs["json"]
        name = payload["model"]
        seen.append(name)
        if name != "primary":
            ctx = json.loads(payload["messages"][1]["content"])
            assert ctx["continue_answer"]["tail"] == "Once upon a time"
            assert ctx["tools"] == {}
        if name == "second" or (exhausted and name == "third"):
            yield httpx.Response(429, request=httpx.Request(method, url))
            return
        part = "Once upon a time" if name == "primary" else "upon a time there was a cat."
        piece = json.dumps({"kind": "finish", "answer": part})
        if name == "primary":
            piece = piece[:-2]
        data = {
            "choices": [
                {"delta": {"content": piece}, "finish_reason": "length" if name == "primary" else "stop"}
            ],
            "usage": {"total_tokens": 30},
        }
        yield httpx.Response(
            200, request=httpx.Request(method, url), text="data: " + json.dumps(data) + chr(10)
        )

    monkeypatch.setattr(httpx, "stream", stream)
    worker = Worker(engine, CompatibleModel())
    job = claim(engine)
    assert worker.advance(job)
    Worker(engine, CompatibleModel()).process(job)
    result = get(client, rid)
    run = result["run"]
    assert seen == ["primary", "second", "third"]
    assert run["tokens"] == (30 if exhausted else 60)
    assert run["state"] == ("partially_completed" if exhausted else "completed")
    assert run["result"] == ("Once upon a time" if exhausted else "Once upon a time there was a cat.")
    assert sum(e["kind"] == "model_switched" for e in result["events"]) == 2


@pytest.mark.parametrize(
    "bad,code",
    [
        ("not-json", "invalid_json"),
        ('{"kind":"plan","plan":["search"]}', "invalid_decision"),
        ('{"kind":"finish","answer":"unverified draft","extra":"bad"}', "invalid_decision"),
        (
            '{"kind":"call","tool":"workspace.artifact","arguments":{"title":"unsafe","text":"do not save"},"extra":1}',
            "invalid_decision",
        ),
        (None, "invalid_stream"),
    ],
)
def test_bad_provider_reply_switches_without_replaying(workspace, monkeypatch, bad, code):
    import json
    from contextlib import contextmanager

    import httpx

    from relay.model import CompatibleModel

    engine, app = workspace
    client = account(app)
    monkeypatch.setenv("RELAY_MODEL_API_KEY", "fixture")
    monkeypatch.setenv("RELAY_MODEL", "primary")
    monkeypatch.setattr("relay.api.validate_model", lambda name: True)
    monkeypatch.setattr(
        "relay.api.model_catalog",
        lambda: {"providers": [{"models": [{"available": True, "tier": "quota", "id": "backup"}]}]},
    )
    rid = client.post(
        "/api/runs", json={"prompt": "hello", "model": "primary", "backups": ["backup"]}
    ).json()["id"]
    seen = []

    @contextmanager
    def stream(method, url, **kwargs):
        payload = kwargs["json"]
        seen.append(payload["model"])
        if payload["model"] == "backup":
            ctx = json.loads(payload["messages"][1]["content"])
            assert "continue_answer" not in ctx
            assert ctx["failures"][-1]["tool"] == "model"
            part = json.dumps({"kind": "finish", "answer": "recovered"})
        else:
            part = bad
        data = {
            "choices": [{"delta": {"content": part}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 23},
        }
        yield httpx.Response(
            200,
            request=httpx.Request(method, url),
            text="data: " + (json.dumps(data) if part else "broken") + chr(10),
        )

    monkeypatch.setattr(httpx, "stream", stream)
    Worker(engine, CompatibleModel()).tick()
    snap = get(client, rid)
    assert seen == ["primary", "backup"]
    assert snap["run"]["result"] == "recovered"
    assert not client.get("/api/artifacts").json()
    if bad:
        assert snap["run"]["tokens"] == 46
    assert any(e["kind"] == "model_switched" and e["detail"]["reason"] == code for e in snap["events"])


@pytest.mark.parametrize("kind", ["batch", "delegate"])
def test_duplicate_parallel_step_corrected_without_replay(workspace, kind):
    engine, app = workspace
    client = account(app)
    rid = submit(client, "Sequential lookup")

    class Model:
        def decide(self, ctx):
            if not ctx["plan"]:
                return Decision(
                    kind="plan", plan=[{"objective": "First"}, {"objective": "Second", "depends_on": [0]}]
                ), 1
            assert not ctx["parallel_allowed"]
            if not ctx["steps"]:
                return Decision(kind="call", tool="sample.inbox", step=0, arguments={"query": "design"}), 1
            if len(ctx["steps"]) == 2:
                return Decision(kind="finish", answer="Done"), 1
            assert ctx["ready_steps"] == [1]
            if not ctx["failures"]:
                if kind == "delegate":
                    return Decision(
                        kind=kind, delegates=[dict(role="analyst", objective="Look up", step=1)] * 2
                    ), 1
                return Decision(
                    kind=kind, calls=[dict(tool="sample.inbox", arguments={"query": "bad"}, step=1)] * 2
                ), 1
            assert "step=1" in ctx["failures"][-1]["error"]
            return Decision(kind="call", tool="sample.inbox", step=1, arguments={"query": "weekly"}), 1

    Worker(engine, Model()).tick()
    snap = get(client, rid)
    assert snap["run"]["result"] == "Done"
    assert sum(e["kind"] == "tool_succeeded" for e in snap["events"]) == 2
    assert not any(e["kind"] == "parallel_started" for e in snap["events"])
    assert any(e["detail"].get("code") == "parallel_steps" for e in snap["events"])


def test_repeated_bad_parallel_decision_bounded(workspace):
    engine, app = workspace
    client = account(app)
    rid = submit(client, "lookup")
    plan = Decision(kind="plan", plan=[{"objective": "A"}, {"objective": "B", "depends_on": [0]}])
    group = Decision(kind="batch", calls=[dict(tool="sample.inbox", step=i) for i in [0, 1]])
    Worker(engine, Sequence(plan, group, group, group)).tick()
    snap = get(client, rid)
    assert snap["run"]["state"] == "failed"
    assert sum(e["kind"] == "tool_rejected" for e in snap["events"]) == 3
    assert not any(e["kind"] == "tool_started" for e in snap["events"])


def test_observation_recovery_and_private_copy(workspace, monkeypatch):
    engine, app = workspace
    client, other = account(app), account(app, "other@example.test")
    router = ToolRouter(engine)
    original = router.execute

    def execute(owner, action):
        if action["tool"] == "sample.inbox":
            return {"value": "x" * 6000}
        return original(owner, action)

    monkeypatch.setattr(router, "execute", execute)
    rid = submit(client, "read results")
    worker = Worker(
        engine,
        Sequence(
            Decision(kind="call", tool="sample.inbox", arguments={"bad": "secret-value"}),
            Decision(kind="call", tool="sample.inbox", arguments={"bad": "secret-value"}),
            Decision(kind="call", tool="sample.inbox", arguments={"query": ""}),
            Decision(kind="call", tool="workspace.observation", arguments={"id": "not-valid"}),
            Decision(kind="finish", answer="ok"),
        ),
        router,
    )
    worker.tick()
    snap = get(client, rid)
    assert snap["run"]["state"] == "completed"
    reasons = [e["detail"]["reason"] for e in snap["events"] if e["kind"] == "tool_rejected"]
    assert "query" in reasons[0] and "secret-value" not in reasons[0]
    assert "observation_id" in reasons[-1]
    child = client.post(f"/api/runs/{rid}/control", json={"operation": "fork"}).json()["id"]
    with engine.connect() as conn:

        def ref(run):
            return conn.scalar(select(runs.c.checkpoint).where(runs.c.id == run))["steps"][0][
                "observation_id"
            ]

        old, new = ref(rid), ref(child)
    assert old != new
    url = f"/api/runs/{child}/observations/"
    assert client.get(url + old).status_code == 404
    assert other.get(url + new).status_code == 404
    assert client.get(url + new).status_code == 200
    Worker(
        engine,
        Sequence(
            Decision(kind="call", tool="workspace.observation", arguments={"observation_id": new}),
            Decision(kind="call", tool="workspace.observation", arguments={"id": new, "offset": "4000"}),
            Decision(kind="finish", answer="read"),
        ),
        router,
    ).tick()
    with engine.connect() as conn:
        cp = conn.scalar(select(runs.c.checkpoint).where(runs.c.id == child))
    assert cp["steps"][1]["result"]["next_offset"] == 4000
    assert cp["steps"][2]["result"]["next_offset"] is None
    assert "observation_id" not in cp["steps"][1]


def test_observation_rejects_extra_and_unsafe_fields():
    router = ToolRouter(None)
    name = "workspace.observation"
    schema = router.discover(name)
    for extra in [
        {"offset": -1},
        {"offset": 1.2},
        {"offset": True},
        {"offset": "-1"},
        {"owner": "other"},
        {"observation_id": "ambiguous"},
    ]:
        with pytest.raises(ToolError):
            router.prepare("one", name, {"id": "a" * 36, **extra}, schema)


def test_auxiliary_page_keeps_plan_slot(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    rid = submit(client, "Two steps")
    router = ToolRouter(engine)
    original = router.execute
    monkeypatch.setattr("relay.worker.MAX_STEPS", 2)

    def execute(owner, action):
        if action["tool"] == "sample.inbox":
            return {"large": "x" * 5000}
        return original(owner, action)

    monkeypatch.setattr(router, "execute", execute)

    class Model:
        def decide(self, ctx):
            if not ctx["plan"]:
                return Decision(
                    kind="plan", plan=[{"objective": "Read"}, {"objective": "Compare", "depends_on": [0]}]
                ), 1
            if not ctx["steps"]:
                return Decision(kind="call", tool="sample.inbox", arguments={"query": "one"}, step=0), 1
            if len(ctx["steps"]) == 1:
                return Decision(
                    kind="call",
                    tool="workspace.observation",
                    arguments={"id": ctx["steps"][0]["observation_id"]},
                ), 1
            if ctx["ready_steps"]:
                assert ctx["steps"][-1]["result"]["next_offset"] == 4000
                assert ctx["ready_steps"] == [1]
                return Decision(kind="call", tool="sample.inbox", arguments={"query": "two"}, step=1), 1
            return Decision(kind="finish", answer="ok"), 1

    Worker(engine, Model(), router).tick()
    assert get(client, rid)["run"]["result"] == "ok"
