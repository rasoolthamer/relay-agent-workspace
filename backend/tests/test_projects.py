from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_workspace import account, submit

from relay.db import runs, transaction
from relay.projects import DEEP, STATUS, append_cell, prior_job, signature
from relay.tools import ToolError
from relay.verification import collect


def test_query_is_independent_of_plan_index():
    assert signature(DEEP, {"query": " Test   Alpha "}, 0) == signature(DEEP, {"query": "test alpha"}, 3)
    assert signature(DEEP, {"query": "A"}, 0) != signature(DEEP, {"query": "B"}, 0)
    assert signature("web.search", {"query": "A", "news": True}, 0) != signature(
        "web.search", {"query": "A"}, 0
    )
    assert signature("sample.inbox", {}, 0) != signature("sample.inbox", {}, 2)


def test_cell_validation_keeps_previous_source_unchanged():
    project = dict(phases=["code", "check"], source="x=2\n")
    for code in ("import nonexistent_lib", "assert [", "pass", "assert x"):
        with pytest.raises(ToolError):
            append_cell(project, code, 1)
    assert append_cell(project, "assert x==2\nassert x>0\nassert x<3\nprint(x)", 1).startswith("x=2\nassert")
    assert project["source"] == "x=2\n"


def test_status_records_evidence_once():
    cp = {}
    data = {
        "structured_content": {
            "result": {"sources": [{"url": "https://example.org/paper", "excerpt": "sample"}]}
        }
    }
    assert len(collect(cp, STATUS, data)) == 1
    assert not collect(cp, STATUS, data)
    assert cp["evidence"][0]["passage"] == "sample"


def test_prior_job_requires_owner_and_same_branch(workspace):
    engine, app = workspace
    first = account(app)
    owner = first.get("/api/me").json()["id"]
    other = account(app, "other@example.test").get("/api/me").json()["id"]
    rid = submit(first, "example")
    jid = uuid4()
    step = {"tool": DEEP, "result": {"structured_content": {"job_id": jid.hex}}}
    with transaction(engine) as conn:
        conn.execute(
            runs.update()
            .where(runs.c.owner == owner, runs.c.id == rid)
            .values(state="timed_out", checkpoint={"steps": [step], "forked_from": "original"})
        )
        run = SimpleNamespace(prompt="example", owner=other, created=1e11)
        assert prior_job(conn, run, {"forked_from": "original"}) is None
        run.owner = owner
        assert prior_job(conn, run, {"forked_from": "unrelated"}) is None
        assert prior_job(conn, run, {"forked_from": "original"}) == str(jid)


def test_local_program_size_and_standalone_replacement(monkeypatch):
    from pydantic import ValidationError

    from relay.sandbox import WASI_CODE_LIMIT, Job, WasiJob

    monkeypatch.setattr("relay.tools.local_wasi", lambda: True)
    source = "#" + ("a" * 9000) + "\nx=2\nassert x>0\nassert x==2\nassert x<3\nprint(x)\n"
    project = dict(source="raise Exception()\n", phases=["check"], standalone=True)
    assert append_cell(project, source, 0) == source
    assert WasiJob(language="python", code=source).code == source
    with pytest.raises(ValidationError):
        Job(language="python", code=source)
    with pytest.raises(ToolError):
        append_cell(project, "#" * WASI_CODE_LIMIT + source, 0)
