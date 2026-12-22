"""Lease-independent control operations and execution boundaries."""

import os
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import TypedDict

from opentelemetry import trace
from sqlalchemy import select, update

from .db import approvals, now, observations, runs, uid
from .store import emit, enqueue, row
from .tools import ToolError

TERMINAL = {"completed", "failed", "denied", "cancelled", "timed_out", "partially_completed"}
TRANSITIONS = {
    "created": {"queued"},
    "queued": {"running", "paused", "cancelled", "failed", "timed_out"},
    "running": {"running", "queued", "waiting_approval", "waiting_user", "paused", *TERMINAL},
    "paused": {"queued", "cancelled"},
    "waiting_user": {"queued", "cancelled"},
    "waiting_approval": {"queued", "cancelled", "denied", "failed", "timed_out"},
}


class AgentState(TypedDict, total=False):
    version: int
    checkpoint_id: str
    deadline: float
    phase: str
    discoveries: dict
    steps: list
    tokens: int
    cost: float
    decisions: int
    external_inflight: bool


def check(old, new):
    if new not in TRANSITIONS.get(old, set()):
        raise ToolError("Invalid run transition")


def phase(run):
    cp = run.checkpoint
    if run.state == "running":
        return cp.get("phase", "running")
    if run.state == "queued" and run.attempts and run.available > now():
        return "retrying"
    return run.state


def safe_branch(cp):
    return not (
        cp.get("external_inflight") or cp.get("pending") or cp.get("writes") or cp.get("parallel")
    ) and all(
        step.get("tool")
        in {
            "web.search",
            "sample.inbox",
            "mcp.nexus.web_search",
            "mcp.nexus.web_extract",
            "workspace.observation",
        }
        for step in cp["steps"]
    )


def project(run):
    cp = run.checkpoint
    done = cp.get("completed_plan_steps", [])
    return dict(
        agent=cp.get("agent", "Relay"),
        can_branch=run.origin == "manual" and run.state in TERMINAL and safe_branch(cp),
        can_pause=run.state in {"running", "queued"}
        and not cp.get("pending")
        and not cp.get("external_inflight"),
        skills=cp.get("skills", []),
        artifacts=cp.get("artifact_refs", []),
        phase=phase(run),
        version=cp.get("version", 0),
        checkpoint_id=cp.get("checkpoint_id"),
        question=cp.get("question"),
        discoveries=list(cp.get("discoveries", {})),
        tasks=[
            dict(
                id=cp.get("task_ids", {}).get(str(i), str(i)),
                objective=t["objective"],
                depends_on=t["depends_on"],
                status="completed"
                if i in done
                else "ready"
                if set(t["depends_on"]) <= set(done)
                else "blocked",
            )
            for i, t in enumerate(cp.get("plan", []))
        ],
    )


def budget_seconds():
    return max(1, int(os.getenv("RELAY_RUN_SECONDS", "900")))


def stamp(cp):
    cp.update(version=cp.get("version", 0) + 1, checkpoint_id=uid())


def transition(conn, run, state, activity=None, **fields):
    check(run.state, state)
    conn.execute(
        update(runs)
        .where(runs.c.id == run.id, runs.c.owner == run.owner)
        .values(state=state, lease=None, lease_until=0, **fields)
    )
    emit(
        conn,
        run.owner,
        run.id,
        state,
        **(activity or {}),
        **{k: v for k, v in fields.items() if k in {"error", "result"}},
    )


def control(conn, run, operation, answer=None):
    cp = dict(run.checkpoint)
    if cp.get("external_inflight") or cp.get("pending"):
        raise ToolError("Resolve or reconcile the pending action first")
    if operation == "pause" and run.state in {"running", "queued"}:
        cp["was_running"] = run.state == "running"
        cp["paused_at"] = now()
        cp.pop("draft", None)
        stamp(cp)
        transition(conn, run, "paused", checkpoint=cp)
    elif operation == "resume" and run.state in {"paused", "waiting_user"}:
        if run.state == "waiting_user":
            if not answer or not answer.strip():
                raise ToolError("An answer is required")
            cp["clarification"] = {"question": cp.pop("question"), "answer": answer.strip()}
        if "deadline" in cp:
            cp["deadline"] += max(0, now() - cp.pop("paused_at", now()))
        cp["phase"] = "running"
        stamp(cp)
        transition(
            conn,
            run,
            "queued",
            checkpoint=cp,
            available=max(run.available, now()),
            attempts=max(0, run.attempts - 1) if cp.pop("was_running", False) else run.attempts,
        )
    elif operation in {"fork", "retry"}:
        if (
            run.origin != "manual"
            or run.state not in TERMINAL
            or (operation == "retry" and run.state not in {"failed", "timed_out", "partially_completed"})
        ):
            raise ToolError("Cannot branch this run")
        if not safe_branch(cp):
            raise ToolError("Only safe read checkpoints can be branched")
        identifier = enqueue(
            conn,
            run.owner,
            run.prompt,
            parent=cp.get("parent"),
            model=cp.get("model"),
            use_memory=cp.get("use_memory", True),
            backups=cp.get("backups", []),
            engineering=cp.get("engineering", False),
        )
        child = dict(row(conn, runs, run.owner, identifier).checkpoint)
        if cp.get("engineering") and operation == "retry":
            import copy

            child["coding"] = copy.deepcopy(cp.get("coding", {}))
            child["coding"]["failures"] = 0
            child["coding"]["until"] = now() + 5400
            for key in ("tokens", "decisions", "cost", "route"):
                if key in cp:
                    child[key] = cp[key]
            child["deadline"] = now() + 360
        for key in (
            "steps",
            "plan",
            "order",
            "task_ids",
            "completed_plan_steps",
            "evidence",
            "research",
            "clarification",
            "confirmed_calls",
        ):
            if key in cp:
                child[key] = cp[key]
        # Offloaded results remain private to each run, even for the same owner.
        copied = []
        boundary = len(child["steps"])
        for original in child["steps"] + cp.get("input_refs", []):
            step = dict(original)
            if source_id := step.get("observation_id"):
                payload = conn.scalar(
                    select(observations.c.payload).where(
                        observations.c.owner == run.owner,
                        observations.c.run_id == run.id,
                        observations.c.id == source_id,
                    )
                )
                if payload is None:
                    raise ToolError("Source observation unavailable")
                step["observation_id"] = uid()
                conn.execute(
                    observations.insert().values(
                        id=step["observation_id"],
                        owner=run.owner,
                        run_id=identifier,
                        payload=payload,
                        created=now(),
                    )
                )
            copied.append(step)
        child["steps"] = copied[:boundary]
        child["input_refs"] = copied[boundary:]
        child["document_hash"] = cp.get("document_hash")
        child["forked_from"] = run.id
        stamp(child)
        conn.execute(
            update(runs).where(runs.c.id == identifier, runs.c.owner == run.owner).values(checkpoint=child)
        )
        if child.get("evidence"):
            emit(
                conn,
                run.owner,
                identifier,
                "search_sources",
                filtered=True,
                sources=[{k: v for k, v in s.items() if k != "passage"} for s in child["evidence"]],
            )
        emit(conn, run.owner, identifier, "forked", source=run.id)
        return identifier
    else:
        raise ToolError("Operation unavailable in current state")
    return run.id


class Hook(StrEnum):
    AGENT = "agent"
    MODEL = "model"
    TOOL = "tool"
    PLAN = "plan"
    MEMORY = "memory"
    CHECKPOINT = "checkpoint"
    VERIFY = "verify"


@dataclass(frozen=True)
class Boundary:
    hook: Hook
    run_id: str
    name: str = ""


class Pipeline:
    """Trusted observers receive immutable metadata, never callable authorization gates."""

    def __init__(self, observers=()):
        self.observers = tuple(observers)
        self.tracer = trace.get_tracer("relay.worker")

    @contextmanager
    def span(self, hook: Hook, run_id: str, name: str = ""):
        boundary = Boundary(hook, run_id, name)
        with self.tracer.start_as_current_span(
            "relay." + hook.value,
            record_exception=False,
            set_status_on_exception=False,
            attributes={"run.id": run_id, "action": name},
        ) as span:
            for observer in self.observers:
                observer("before", boundary)
            try:
                yield
            except Exception as error:
                span.set_status(trace.StatusCode.ERROR)
                span.set_attribute("error.type", type(error).__name__)
                for observer in reversed(self.observers):
                    observer("error", boundary)
                raise
            else:
                for observer in reversed(self.observers):
                    observer("after", boundary)


def approval_ttl():
    return max(1, int(os.getenv("RELAY_APPROVAL_SECONDS", "900")))


def expire_approval(conn, run, approval):
    if (
        approval.state == "pending"
        and run.state == "waiting_approval"
        and approval.created + approval_ttl() <= now()
    ):
        conn.execute(
            update(approvals)
            .where(approvals.c.owner == run.owner, approvals.c.id == approval.id)
            .values(state="expired")
        )
        transition(conn, run, "timed_out", error="Approval expired")
        return True
    return False
