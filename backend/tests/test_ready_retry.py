import pytest
from jsonschema import Draft202012Validator
from test_workspace import account, get, submit

from relay.model import CompatibleModel, Decision, PlanStep, focus_local_plan, local_decision_schema
from relay.tools import ToolError
from relay.worker import Worker, claim


def test_isolated_python_can_correct_its_own_import_failure(workspace, monkeypatch):
    engine, app = workspace
    user = account(app)
    rid = submit(user, "Run a Python check")
    monkeypatch.delenv("RELAY_SANDBOX_URL", raising=False)
    monkeypatch.delenv("RELAY_SANDBOX_TOKEN", raising=False)
    monkeypatch.setattr("relay.sandbox.wasi_enabled", lambda: True)
    calls = []

    def execute(args):
        calls.append(args["code"])
        if len(calls) == 1:
            raise ToolError("Isolated Python failed: GuestError: ModuleNotFoundError")
        return {"exit_code": 0, "stdout": "2", "stderr": "", "files": []}

    monkeypatch.setattr("relay.tools.execute_sandbox", execute)

    class Agent:
        def decide(self, ctx):
            assert "Standard library only" in ctx["tools"]["sandbox.run"]
            if not ctx["plan"]:
                return Decision(kind="plan", plan=[PlanStep(objective="Check Python")]), 1
            if ctx["steps"]:
                return Decision(kind="finish", answer="2"), 1
            code = "print(1+1)" if ctx["failures"] else "import unavailable"
            return Decision(
                kind="call", tool="sandbox.run", step=0, arguments={"language": "python", "code": code}
            ), 1

    Worker(engine, model=Agent()).tick()
    assert get(user, rid)["run"]["state"] == "completed"
    assert calls == ["import unavailable", "print(1+1)"]


def test_local_repeated_read_failures_cannot_move_to_another_step():
    ctx = dict(
        plan=[{"objective": "One"}, {"objective": "Two"}],
        ready_steps=[1, 0],
        tools={"web.search": "", "sample.inbox": ""},
        failures=[{"tool": "web.search", "step": 1}] * 2,
    )
    focused = focus_local_plan(ctx)
    assert focused["current_objective"] == {"step": 1, "objective": "Two"}
    assert "current_objective" not in ctx
    valid = Draft202012Validator(CompatibleModel.decision_schema(focused)).is_valid
    call = dict(kind="call", tool="web.search", arguments={"query": "example"})
    assert not valid(dict(call, step=1))
    assert not valid(dict(call, step=0))
    assert valid(dict(call, step=1, tool="sample.inbox"))
    ctx["failures"] = []
    assert Draft202012Validator(CompatibleModel.decision_schema(ctx)).is_valid(dict(call, step=0))
    ctx["steps"] = [{"tool": "web.search", "result": {"results": []}}] * 2
    assert not Draft202012Validator(CompatibleModel.decision_schema(ctx)).is_valid(dict(call, step=0))


def test_planned_ollama_call_requires_ready_index_and_valid_arguments():
    ctx = dict(plan=[{}, {}, {}], ready_steps=[0, 2], tools={"web.search": "", "workspace.observation": ""})
    valid = Draft202012Validator(CompatibleModel.decision_schema(ctx)).is_valid
    call = dict(kind="call", tool="web.search", arguments={"query": "example"})
    assert not valid(call)
    assert valid(dict(call, step=0)) and valid(dict(call, step=2))
    assert not valid(dict(call, step=1))
    assert not valid(dict(call, step=0, arguments={}))
    assert valid(dict(kind="clarify", answer="Which file?"))
    read = dict(kind="call", tool="workspace.observation", arguments={"id": "a" * 36})
    assert not valid(read)
    ctx["steps"] = [{"tool": "web.search", "observation_id": "a" * 36}]
    with_data = Draft202012Validator(CompatibleModel.decision_schema(ctx)).is_valid
    assert with_data(read)
    assert not with_data(dict(read, arguments={"id": "b" * 36}))
    assert not valid(dict(kind="finish", answer="Done"))
    ctx["ready_steps"] = []
    assert Draft202012Validator(CompatibleModel.decision_schema(ctx)).is_valid(
        dict(kind="finish", answer="Done")
    )


def test_retry_claim_and_single_ready_step(workspace):
    engine, app = workspace
    client = account(app)
    owner = client.get("/api/me").json()["id"]
    other = account(app, "other@example.test").get("/api/me").json()["id"]
    source = submit(client, "Test tool failure")
    Worker(engine).tick()
    assert get(client, source)["run"]["state"] == "failed"
    different = submit(client, "Search sample inbox")
    with pytest.raises(ToolError):
        claim(engine, retry=(other, source))
    job = claim(engine, retry=(owner, source))
    assert job[0] == owner and job[1] not in (source, different)

    class Agent:
        def decide(self, ctx):
            if not ctx["plan"]:
                return Decision(kind="plan", plan=[PlanStep(objective="Read inbox")]), 1
            if ctx["steps"]:
                assert ctx["steps"][0]["step"] == 0
                return Decision(kind="finish", answer="Read inbox"), 1
            return Decision(kind="call", tool="sample.inbox", arguments={"query": ""}), 1

    Worker(engine, model=Agent()).process(job)
    retry = get(client, job[1])
    assert retry["run"]["state"] == "completed"
    assert any(e["kind"] == "forked" and e["detail"]["source"] == source for e in retry["events"])
    assert get(client, different)["run"]["state"] == "queued"
    with pytest.raises(ToolError):
        claim(engine, retry=(owner, job[1]))


def test_ambiguous_step_needs_correction(workspace):
    engine, app = workspace
    user = account(app)
    rid = submit(user, "Read two samples")

    class Agent:
        def decide(self, ctx):
            if not ctx["plan"]:
                return Decision(kind="plan", plan=[PlanStep(objective=x) for x in ("One", "Two")]), 1
            if not ctx["ready_steps"]:
                return Decision(kind="finish", answer="Done"), 1
            schema = local_decision_schema(ctx)
            assert schema["properties"]["step"]["enum"] == ctx["ready_steps"]
            step = None
            if ctx["failures"]:
                assert "[0, 1]" in ctx["failures"][-1]["error"]
                step = ctx["ready_steps"][0]
            return Decision(kind="call", tool="sample.inbox", arguments={"query": str(step)}, step=step), 1

    Worker(engine, model=Agent()).tick()
    snap = get(user, rid)
    assert snap["run"]["state"] == "completed"
    assert sum(e["kind"] == "tool_started" for e in snap["events"]) == 2
    assert sum(e["kind"] == "tool_rejected" for e in snap["events"]) == 1


def test_unplanned_local_call_confined_to_catalog():
    from jsonschema import Draft202012Validator
    from relay.model import ollama_decision_schema

    schema = ollama_decision_schema({"tools": {"workspace.artifact": "write"}, "steps": []})
    validate = Draft202012Validator(schema).is_valid
    call = {"kind": "call", "tool": "workspace.artifact", "arguments": {"title": "test.py", "text": "pass"}}
    assert validate(call)
    assert not validate({**call, "tool": "unknown"})
    assert not validate({**call, "arguments": {}})
