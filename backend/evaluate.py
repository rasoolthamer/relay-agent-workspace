"""Run reproducible worker evaluations against isolated synthetic tasks."""

import argparse
import json
import math
import os
import tempfile
import time
from pathlib import Path

from alembic import command
from alembic.config import Config


def evaluate(repeats, scratch):
    os.environ.update(
        DATABASE_URL="sqlite:///" + Path(scratch, "eval.db").as_posix(),
        RELAY_MODEL_MODE="demo",
        RELAY_MEMORY_MODE="enabled",
    )
    for name in ("RELAY_MCP_SERVERS", "COMPOSIO_API_KEY", "RELAY_SANDBOX_URL", "RELAY_MODEL_FALLBACKS"):
        os.environ.pop(name, None)
    command.upgrade(Config("alembic.ini"), "head")
    from relay.db import make_engine, runs, transaction, uid, users
    from relay.store import enqueue, remember, row
    from relay.worker import Worker

    cases = [
        json.loads(line) for line in Path("../evals/cases.jsonl").read_text(encoding="utf8").splitlines()
    ]
    engine = make_engine()
    worker = Worker(engine)
    results = []
    for _ in range(repeats):
        for case in cases:
            if case["mode"] != "demo":
                continue
            owner = uid()
            with transaction(engine) as conn:
                conn.execute(
                    users.insert().values(id=owner, email=owner + "@example.test", password="locked")
                )
                if case.get("memory"):
                    remember(conn, owner, case["memory"], "semantic", "eval", None)
                rid = enqueue(conn, owner, case["prompt"])
            start = time.perf_counter()
            worker.tick()
            elapsed = 1000 * (time.perf_counter() - start)
            with transaction(engine) as conn:
                run = row(conn, runs, owner, rid)
            passed = (
                run.state == case["state"]
                and [step["tool"] for step in run.checkpoint["steps"]] == case["expected_tools"]
                and case.get("result_contains", "") in (run.result or run.error or "")
            )
            results.append((case["id"], elapsed, passed))
    engine.dispose()
    times = sorted(elapsed for _, elapsed, _ in results)
    failures = [name for name, _, passed in results if not passed]
    print(
        json.dumps(
            dict(
                samples=len(times),
                failed=failures,
                passed=len(times) - len(failures),
                milliseconds={
                    str(p): round(times[math.ceil(len(times) * p / 100) - 1], 2) for p in (50, 95, 99)
                },
                manual_cases=[c["id"] for c in cases if c["mode"] != "demo"],
            )
        )
    )
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=10, choices=range(1, 101))
    with tempfile.TemporaryDirectory() as folder:
        raise SystemExit(evaluate(parser.parse_args().repeat, folder))
