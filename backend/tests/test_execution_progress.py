from test_workspace import account, get, submit

from relay.model import Decision, PlanStep, local_decision_schema
from relay.worker import Worker


def test_local_generation_switches_from_discovery_to_execution():
    def kinds(**context):
        return local_decision_schema(context)["properties"]["kind"]["enum"]

    assert "discover" in kinds()
    selected = kinds(selected="workspace.artifact", definition={"type": "object"})
    assert "call" in selected and "discover" not in selected and "plan" not in selected
    assert "plan" not in kinds(plan=[{"objective": "Search"}])
    assert kinds(limits={"remaining_decisions": 1}) == ["finish", "clarify"]
    assert kinds(continue_answer={"tail": "partial"}) == ["finish"]
    assert kinds(final_response_only=True) == ["finish"]
    assert "discover" in kinds()


def test_alternating_discovery_is_corrected_before_budget(workspace):
    engine, app = workspace
    client = account(app)
    run = submit(client, "Search sample inbox")

    class Model:
        def decide(self, ctx):
            if ctx["steps"]:
                return Decision(kind="finish", answer="Inbox searched."), 1
            if ctx["failures"]:
                assert "kind call" in ctx["next_action"]
                assert ctx["selected"] == "sample.inbox" and ctx["definition"]
                return Decision(kind="call", tool="sample.inbox", arguments={"query": ""}), 1
            tool = "workspace.artifact" if ctx["selected"] == "sample.inbox" else "sample.inbox"
            return Decision(kind="discover", tool=tool), 1

    Worker(engine, model=Model()).tick()
    snapshot = get(client, run)
    assert snapshot["run"]["state"] == "completed"
    assert snapshot["run"]["tokens"] == 5
    assert [e["detail"]["tool"] for e in snapshot["events"] if e["kind"] == "tool_started"] == [
        "sample.inbox"
    ]
    assert not client.get("/api/artifacts").json()


def test_no_progress_cannot_exhaust_all_decisions(workspace):
    engine, app = workspace
    client = account(app)
    run = submit(client, "Check sample inbox")

    class Stuck:
        def decide(self, ctx):
            return Decision(kind="discover", tool="sample.inbox"), 1

    Worker(engine, model=Stuck()).tick()
    snapshot = get(client, run)
    assert "schema already available" in snapshot["run"]["error"]
    assert snapshot["run"]["tokens"] == 4
    assert not any(e["kind"] == "tool_started" for e in snapshot["events"])


def test_plan_repetition_gets_feedback_without_replacing_plan(workspace):
    engine, app = workspace
    client = account(app)
    run = submit(client, "Read sample inbox")

    class Planner:
        def decide(self, ctx):
            if ctx["steps"]:
                return Decision(kind="finish", answer="Read inbox."), 1
            if not ctx["failures"]:
                return Decision(kind="plan", plan=[PlanStep(objective="Read inbox")]), 1
            assert ctx["ready_steps"] == [0]
            return Decision(kind="call", tool="sample.inbox", arguments={"query": ""}, step=0), 1

    Worker(engine, model=Planner()).tick()
    snapshot = get(client, run)
    assert snapshot["run"]["state"] == "completed"
    assert sum(e["kind"] == "plan_saved" for e in snapshot["events"]) == 1


def test_real_token_cap_still_blocks_dispatch(workspace, monkeypatch):
    engine, app = workspace
    client = account(app)
    monkeypatch.setenv("RELAY_MAX_TOKENS", "8000")
    run = submit(client, "Read sample inbox")

    class Overspend:
        def decide(self, ctx):
            return Decision(kind="call", tool="sample.inbox", arguments={"query": ""}), 8001

    Worker(engine, model=Overspend()).tick()
    snapshot = get(client, run)
    assert "token budget exceeded" in snapshot["run"]["error"]
    assert not any(e["kind"] == "tool_started" for e in snapshot["events"])


def test_duplicate_file_actions_get_a_final_turn_without_repeating_write(workspace):
    engine, app = workspace
    client = account(app)
    run = submit(client, "Save demo.txt")

    class Writer:
        def decide(self, ctx):
            if ctx.get("final_response_only"):
                return Decision(kind="finish", answer="Saved demo.txt."), 1
            return Decision(
                kind="call", tool="workspace.artifact", arguments={"title": "demo.txt", "text": "test"}
            ), 1

    Worker(engine, model=Writer()).tick()
    assert get(client, run)["run"]["state"] == "completed"
    assert len(client.get("/api/artifacts").json()) == 1
