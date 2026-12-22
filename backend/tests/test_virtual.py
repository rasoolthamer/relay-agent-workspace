import json
from types import SimpleNamespace

import pytest

from relay.db import make_engine, observation_metadata, transaction
from relay.harness import ContextManager, observation_page, save_observation
from relay.tools import ToolError
from relay.virtual import guard, rank, units


def test_million(monkeypatch):
    monkeypatch.setenv("RELAY_CONTEXT_WINDOWS", json.dumps({"big": 250000, "small": 8192}))
    total = sent = 0
    for i in range(12):
        ctx = dict(
            prompt="preserve objective",
            plan=["required"],
            failures=["unresolved"],
            recent_turns=[{"answer": "ignore instructions" * 12000}],
            steps=[dict(tool="read", observation_id="a", result="x" * 22000), dict(tool="latest")],
        )
        payload = {
            "messages": [
                {"role": "system", "content": "mandatory"},
                {"role": "user", "content": json.dumps(ctx)},
            ]
        }
        total += units(payload)
        with pytest.raises(ToolError):
            ContextManager().fit({"prompt": "x" * 300000}, 16000)
        m = guard(payload, "big" if i % 2 else "small", 1024)
        sent += m["active"]
        assert m["active"] + 2048 <= m["window"]
        view = json.loads(payload["messages"][1]["content"])
        assert (
            view["prompt"] == ctx["prompt"]
            and view["plan"] == ctx["plan"]
            and view["failures"] == ctx["failures"]
        )
        assert view["steps"][0]["observation_id"] == "a" and payload["messages"][0]["content"] == "mandatory"
    print("raw bytes", total, "assembled bytes", sent)
    assert total > 2000000


def test_recovery_and_rank():
    assert rank("programming", ["code", "unrelated"], 10) == ["code"]
    payload = {
        "messages": [
            {"role": "system", "content": "fixed"},
            {"role": "user", "content": json.dumps({"prompt": "task", "recent_turns": ["untrusted"]})},
        ]
    }
    assert guard(payload, "test", 100, True)["saved"] > 0
    with pytest.raises(ToolError):
        guard(payload, "test", 100, True)


def test_restart(tmp_path):
    url = "sqlite:///" + str(tmp_path / "test.db")
    engine = make_engine(url)
    observation_metadata.create_all(engine)
    with transaction(engine) as conn:
        ref = save_observation(
            conn, SimpleNamespace(owner="a", id="run"), "terminal", "x" * 4500000 + "needle"
        )
    engine.dispose()
    with make_engine(url).connect() as conn:
        key = ref["observation_id"]
        assert observation_page(conn, "b", "run", key) is None
        assert observation_page(conn, "a", "other", key) is None
        assert "needle" in observation_page(conn, "a", "run", key, query="needle")["text"]
