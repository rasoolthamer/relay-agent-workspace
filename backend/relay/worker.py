import ast
import hashlib
import json
import logging
import os
import random
import signal
import time
from copy import copy
from dataclasses import replace
from datetime import datetime, timezone

import httpx
from croniter import croniter
from sqlalchemy import and_, delete, or_, select, update

from . import projects
from .db import (
    approvals,
    artifacts,
    make_engine,
    memories,
    now,
    rate_limits,
    runs,
    schedules,
    sessions,
    transaction,
    uid,
)
from .delegation import DelegationEngine, parallel, read_with_retry
from .discovery import canonical, discover, prune
from .exports import persist
from .harness import (
    DELIVERY_SYSTEM,
    Budget,
    ContextManager,
    delivery_context,
    outstanding_files,
    ready_steps,
    reset_invalid_delivery,
    revise_plan,
    save_observation,
    size,
    validate_steps,
)
from .model import SYSTEM, CompatibleModel, InterruptedDecision, load_model
from .profile import AgentProfile
from .providers import split_id, zero_token_cost
from .runtime import Hook, Pipeline, approval_ttl, budget_seconds, check, expire_approval, stamp
from .runtime import transition as finish
from .sandbox import local_wasi
from .store import emit, enqueue, fingerprint, remember, row
from .tools import ToolError, ToolRouter, transient
from .verification import collect, link_claims, research_notes, verify

LEASE_SECONDS = 240
MAX_STEPS = int(os.getenv("RELAY_MAX_STEPS", "6"))
MAX_DECISIONS = int(os.getenv("RELAY_MAX_DECISIONS", "15"))
MAX_ATTEMPTS = int(os.getenv("RELAY_MAX_ATTEMPTS", "3"))
logger = logging.getLogger(__name__)


def guide_execution(context, cp):
    remaining = MAX_DECISIONS - cp["decisions"]
    context["limits"]["remaining_decisions"] = remaining
    if cp.get("prefix"):
        return
    if cp.get("duplicate_streak") and cp.get("steps"):
        context["next_action"] = (
            "This exact action already succeeded. Finish with its confirmed result or take a different "
            "action for an unfinished request. Report any gaps."
        )
        if (
            cp["duplicate_streak"] >= 2
            and not context["ready_steps"]
            and not outstanding_files(context["prompt"], cp)
        ):
            context["final_response_only"] = True
    elif remaining == 1:
        context["next_action"] = (
            "Last decision. Finish from confirmed results, state any gaps. Do not start new work."
        )
    elif context.get("selected"):
        context["next_action"] = (
            "Use kind call with the selected tool and arguments matching definition if needed. "
            "Discovery already succeeded. Do not discover again. Otherwise finish or clarify."
        )
    elif cp.get("plan") and context["ready_steps"]:
        context["next_action"] = (
            f"The plan is saved. Execute a ready step with kind call. Include step={context['ready_steps'][0]} "
            "for the first ready objective, or the matching index for another ready objective. "
            "Only replan after new evidence or an execution failure."
        )
    elif cp.get("plan"):
        context["next_action"] = "All planned steps are complete. Verify and finish."
    elif cp["steps"]:
        context["next_action"] = (
            "The last action succeeded. Use kind finish to report the result unless the user requested more work."
        )


def next_time(cron, timestamp):
    return croniter(cron, datetime.fromtimestamp(timestamp, timezone.utc)).get_next(datetime).timestamp()


def schedule_due(engine):
    timestamp = now()
    with transaction(engine) as conn:
        ready = (
            conn.execute(
                select(schedules)
                .where(
                    schedules.c.enabled.is_(True),
                    schedules.c.next_at <= timestamp,
                )
                .order_by(schedules.c.next_at)
                .limit(20)
                .with_for_update(skip_locked=True)
            )
            .mappings()
            .all()
        )
        for item in ready:
            enqueue(
                conn, item.owner, item.prompt, "schedule", item.scope, f"schedule:{item.id}:{item.next_at}"
            )
            changes = {"next_at": next_time(item.cron, timestamp)} if item.cron else {"enabled": False}
            conn.execute(
                update(schedules)
                .where(schedules.c.id == item.id, schedules.c.owner == item.owner)
                .values(**changes)
            )


def purge_expired(engine):
    timestamp = now()
    with transaction(engine) as conn:
        for owner, rid, aid in conn.execute(
            select(approvals.c.owner, approvals.c.run_id, approvals.c.id)
            .where(approvals.c.state == "pending", approvals.c.created <= timestamp - approval_ttl())
            .limit(100)
        ).all():
            target = row(conn, runs, owner, rid, lock=True)
            approval = row(conn, approvals, owner, aid, lock=True)
            if target and approval:
                expire_approval(conn, target, approval)
        conn.execute(delete(sessions).where(sessions.c.expires <= timestamp))
        conn.execute(delete(memories).where(memories.c.expires <= timestamp))
        conn.execute(delete(rate_limits).where(rate_limits.c.bucket < int(timestamp) // 60 - 1440))


def claim(engine, *, retry=None):
    """A dedicated local worker can claim its own safe retry atomically."""
    timestamp = now()
    with transaction(engine) as conn:
        if retry is not None:
            from .runtime import control
            from .store import lock_owner

            owner, source = retry
            lock_owner(conn, owner)
            parent = row(conn, runs, owner, source, lock=True)
            if not parent:
                raise ToolError("Retry source unavailable")
            identifier = control(conn, parent, "retry")
            timestamp = now()
        query = (
            select(runs)
            .where(
                or_(
                    and_(runs.c.state == "queued", runs.c.available <= timestamp),
                    and_(runs.c.state == "running", runs.c.lease_until <= timestamp),
                )
            )
            .order_by(runs.c.available, runs.c.created)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if retry is not None:
            query = query.where(runs.c.owner == owner, runs.c.id == identifier)
        run = conn.execute(query).mappings().first()
        if not run:
            if retry is not None:
                raise ToolError("Retry could not be claimed")
            return None
        if run.checkpoint.get("external_inflight"):
            finish(
                conn,
                run,
                "failed",
                error="Delivery is uncertain after an interruption. Verify it in the connected app before retrying.",
            )
            return None
        if run.attempts >= MAX_ATTEMPTS:
            finish(conn, run, "failed", error="Recovery attempt limit reached.")
            return None
        check(run.state, "running")
        cp = dict(run.checkpoint)
        cp.setdefault("deadline", timestamp + budget_seconds())
        if cp["deadline"] <= timestamp:
            finish(conn, run, "timed_out", error="Run deadline exceeded")
            return None
        cp["phase"] = "running"
        cp.pop("draft", None)
        stamp(cp)
        lease = uid()
        conn.execute(
            update(runs)
            .where(runs.c.id == run.id, runs.c.owner == run.owner)
            .values(
                state="running",
                checkpoint=cp,
                lease=lease,
                lease_until=timestamp + LEASE_SECONDS,
                attempts=run.attempts + 1,
            )
        )
        emit(conn, run.owner, run.id, "resumed" if run.attempts else "started", attempt=run.attempts + 1)
        return (run.owner, run.id, lease)


def append_suffix(prefix, suffix):
    if not prefix or not suffix:
        return prefix + suffix
    if suffix.startswith(prefix):
        return suffix
    for length in range(min(len(prefix), len(suffix), 1600), 7, -1):
        if prefix.endswith(suffix[:length]):
            return prefix + suffix[length:]
    return prefix + suffix


class Worker:
    def __init__(self, engine, model=None, router=None, observers=(), profile=None):
        self.pipeline = Pipeline(observers)
        self.engine = engine
        self.model = model or load_model()
        self.router = router or ToolRouter(engine)
        self.profile = profile or AgentProfile.from_env()
        self.budget = Budget.from_env()
        if self.profile.token_limit:
            self.budget = replace(self.budget, tokens=min(self.budget.tokens, self.profile.token_limit))
        self.fallbacks = json.loads(os.getenv("RELAY_MODEL_FALLBACKS", "{}"))
        if not isinstance(self.fallbacks, dict):
            raise ValueError("Expected a model fallback mapping")
        for source, target in self.fallbacks.items():
            if (
                not isinstance(target, str)
                or split_id(source)[0] != split_id(target)[0]
                or not zero_token_cost(target)
                or source == target
            ):
                raise ValueError("Fallback must stay on the same provider and use a zero-cost route")
        self.contexts = ContextManager()
        self.delegation = DelegationEngine(self.model, self.router, self.contexts)

    def current(self, conn, job):
        owner, identifier, lease = job
        run = row(conn, runs, owner, identifier, lock=True)
        if run and run.state == "running" and run.lease == lease and run.lease_until > now():
            if now() >= run.checkpoint.get("deadline", float("inf")) and not run.checkpoint.get(
                "external_inflight"
            ):
                finish(conn, run, "timed_out", error="Run deadline exceeded")
                return None
            return run
        return None

    def save(self, conn, run, cp):
        with self.pipeline.span(Hook.CHECKPOINT, run.id):
            stamp(cp)
        conn.execute(
            update(runs)
            .where(runs.c.id == run.id, runs.c.owner == run.owner)
            .values(checkpoint=cp, lease_until=now() + LEASE_SECONDS)
        )

    def process(self, job):
        try:
            with self.pipeline.span(Hook.AGENT, job[1]):
                with self.engine.connect() as conn:
                    active = row(conn, runs, job[0], job[1])
                    coding_job = active and active.checkpoint.get("engineering") is True
                if coding_job:
                    from .coding import advance

                    while advance(self, job):
                        pass
                else:
                    while self.advance(job):
                        pass
        except (ToolError, httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            self.fail(job, exc)

    def fail(self, job, exc):
        with transaction(self.engine) as conn:
            run = self.current(conn, job)
            if not run:
                return
            inflight = run.checkpoint.get("external_inflight")
            if not inflight and run.checkpoint.get("deadline", float("inf")) <= now():
                finish(conn, run, "timed_out", error="Run deadline exceeded")
                return
            info = {"attempt": run.attempts, "max_attempts": MAX_ATTEMPTS}
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                info["http_status"] = status
                info["reason"] = "Provider rate limit" if status == 429 else "Provider HTTP error"
            elif isinstance(exc, httpx.TimeoutException):
                info["reason"] = "Request timed out"
            elif isinstance(exc, httpx.NetworkError):
                info["reason"] = "Network unavailable"
            elif transient(exc):
                info["reason"] = "Temporary tool failure"
            elif isinstance(exc, (ValueError, TypeError, KeyError, IndexError)):
                info["reason"] = "Invalid response format"
            if (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code == 429
                and run.checkpoint.get("engineering") is True
                and not inflight
            ):
                from .model import validate_model

                routes = json.loads(os.getenv("RELAY_CODING_FALLBACKS", "[]"))
                cp = dict(run.checkpoint)
                tried = cp.setdefault("coding", {}).setdefault("routes_used", [])
                current_route = cp.get("route") or cp.get("model")
                if current_route not in tried:
                    tried.append(current_route)
                candidate = next(
                    (name for name in routes if name not in tried and validate_model(name)), None
                )
                if candidate:
                    cp["route"] = candidate
                    tried.append(candidate)
                    self.save(conn, run, cp)
                    finish(conn, run, "queued", available=now() + 1, activity=info)
                    emit(conn, run.owner, run.id, "model_fallback", model=candidate)
                    return
            if transient(exc) and not inflight and run.attempts < MAX_ATTEMPTS:
                delay = 2**run.attempts
                retry_at = now() + delay + random.uniform(0, 0.25)
                if run.checkpoint.get("phase") == "waiting_for_model" and isinstance(
                    self.model, CompatibleModel
                ):
                    cp = dict(run.checkpoint)
                    original = cp.get("model") or self.model.model
                    fallback = self.fallbacks.get(original)
                    if fallback and not cp.get("route"):
                        cp["route"] = fallback
                        self.save(conn, run, cp)
                        emit(conn, run.owner, run.id, "model_fallback", model=fallback)
                finish(conn, run, "queued", available=retry_at, activity=info)
                emit(
                    conn,
                    run.owner,
                    run.id,
                    "retry_scheduled",
                    **info,
                    next_attempt=run.attempts + 1,
                    delay_seconds=delay,
                    retry_at=retry_at,
                )
                return
            message = (
                str(exc)
                if isinstance(exc, ToolError)
                else "Provider operation failed or returned an invalid response."
            )
            if inflight:
                message = "Delivery could not be confirmed. Check the connected app before retrying."
            finish(conn, run, "failed", error=message, activity=info)

    def remember_command(self, conn, run):
        prefix, separator, memory = run.prompt.partition(":")
        if run.origin != "manual" or not separator or prefix.strip().casefold() != "remember":
            return False
        if not self.profile.memory or self.profile.read_only or os.getenv("RELAY_MEMORY_MODE") == "disabled":
            raise ToolError("Agent memory is disabled")
        if len(memory.strip()) > 2000:
            raise ToolError("Memory cannot exceed 2,000 characters")
        try:
            identifier = remember(conn, run.owner, memory, "semantic", "run:" + run.id)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        emit(conn, run.owner, run.id, "memory_saved", memory_id=identifier)
        finish(conn, run, "completed", result="Saved that preference in Memory.")
        return True

    def resume_approval(self, conn, run, cp, catalog):
        pending = cp["pending"]
        action = pending["action"]
        approval = row(conn, approvals, run.owner, pending["id"], lock=True)
        if (
            not approval
            or approval.run_id != run.id
            or approval.state != "approved"
            or approval.created + approval_ttl() <= now()
            or approval.fingerprint != fingerprint(approval.action)
            or approval.fingerprint != fingerprint(action)
            or action["tool"] not in catalog
        ):
            raise ToolError("Approval does not match the pending action")
        return action

    def check_active(self, job):
        with self.engine.connect() as conn:
            item = row(conn, runs, job[0], job[1])
            if not item or item.state != "running" or item.lease != job[2] or item.lease_until <= now():
                raise ToolError("Lease no longer active")
            if item.checkpoint.get("deadline", float("inf")) <= now():
                raise ToolError("Run deadline exceeded")

    def metered_model(self, job, cp):
        adapter = copy(self.model)
        adapter.select_model(cp.get("route") or cp.get("model") or adapter.model)
        previous = 0.0
        renewed = time.monotonic()

        def guard():
            nonlocal previous, renewed
            if time.monotonic() - previous >= 0.5:
                self.check_active(job)
                previous = time.monotonic()
                if previous - renewed >= LEASE_SECONDS / 5:
                    with transaction(self.engine) as conn:
                        if not self.current(conn, job):
                            raise ToolError("Lease no longer active")
                        conn.execute(
                            update(runs)
                            .where(
                                runs.c.id == job[1],
                                runs.c.owner == job[0],
                                runs.c.lease == job[2],
                                runs.c.state == "running",
                            )
                            .values(lease_until=now() + LEASE_SECONDS)
                        )
                    renewed = previous

        adapter.guard = guard

        def record(kind, tokens):
            with transaction(self.engine) as conn:
                if not self.current(conn, job):
                    raise ToolError("Turn stopped")
                emit(
                    conn,
                    job[0],
                    job[1],
                    kind,
                    model=adapter.model,
                    **(
                        {"tokens": tokens}
                        if kind == "model_input" and type(tokens) is int and tokens >= 0
                        else {}
                    ),
                )

        def inspect_context(metrics):
            with transaction(self.engine) as conn:
                if self.current(conn, job):
                    emit(
                        conn,
                        job[0],
                        job[1],
                        "context_inspector",
                        **metrics,
                        cumulative=cp["tokens"],
                        offloaded=sum(s.get("offloaded", 0) for s in cp["steps"] + cp.get("input_refs", [])),
                        subagent=bool(cp.get("parallel")),
                    )

        adapter.context_observer = inspect_context
        adapter.record_usage = record
        return adapter

    def advance(self, job):
        with transaction(self.engine) as conn:
            run = self.current(conn, job)
            if not run or self.remember_command(conn, run):
                return False
            cp = dict(run.checkpoint)
            catalog = self.router.catalog(run.scope, run.origin, owner=run.owner)
            catalog = self.profile.restrict(catalog, self.router, run.owner)
            self.profile.check_model(
                cp.get("route") or cp.get("model") or getattr(self.model, "model", "demo")
            )
            cp["agent"] = self.profile.name
            reset_invalid_delivery(cp, run.prompt)
            prune(cp, catalog)
            pending, group = cp.get("pending"), cp.get("parallel")
            if pending:
                action = self.resume_approval(conn, run, cp, catalog)
            elif not group:
                with self.pipeline.span(Hook.MEMORY, run.id):
                    context = self.contexts.build(conn, run, cp, catalog, allow_memory=self.profile.memory)
                if self.profile.skills is not None:
                    context["skills"] = [s for s in context["skills"] if s["name"] in self.profile.skills]
                if self.profile.instructions:
                    context["agent_instructions"] = self.profile.instructions
                context["limits"]["remaining_tokens"] = self.budget.remaining(cp)
                guide_execution(context, cp)
                cp["skills"] = [s["name"] for s in context["skills"]]
                if cp.get("prefix"):
                    context.update(
                        continue_answer={"tail": cp["prefix"][-1600:]},
                        tools={},
                        definition=None,
                        selected=None,
                    )
                context["parallel_allowed"] = bool(
                    self.profile.parallel
                    and not cp.get("prefix")
                    and len(context["ready_steps"]) >= 2
                    and len(cp["steps"]) - cp.get("inherited_reads", 0) + 2 <= MAX_STEPS
                )
                before = size(context)
                remaining = self.budget.remaining(cp)
                if cp["decisions"] >= MAX_DECISIONS:
                    raise ToolError(
                        f"Run reached its limit of {MAX_DECISIONS} model decisions. Split the remaining work into a smaller task."
                    )
                if remaining <= 0:
                    raise ToolError(
                        "Run token budget exhausted"
                        if cp["tokens"] >= self.budget.tokens
                        else "Run cost budget exhausted"
                    )
                reserve = 0
                if isinstance(self.model, CompatibleModel):
                    system = SYSTEM
                    if (
                        run.origin == "manual"
                        and not cp["steps"]
                        and not cp.get("project")
                        and (cp.get("route") or cp.get("model") or "").startswith("ollama::")
                        and local_wasi()
                        and (phases := projects.phases(run.prompt, cp, catalog))
                    ):
                        prior = projects.prior_job(conn, run, cp) if projects.STATUS in catalog else None
                        if prior or projects.SEARCH in catalog:
                            cp["project"] = {"phases": phases, "job": prior, "standalone": True}
                    if cp.get("project") and not cp.get("prefix"):
                        context = projects.context(context, cp)
                        system = projects.SYSTEM
                        maximum = min(self.contexts.limit, remaining - len(system.encode()) - 512)
                        if size(context) > maximum:
                            context.pop("failed_cell", None)
                        if size(context) > maximum:
                            raise ToolError("Insufficient space for a complete project decision")
                    elif (
                        run.origin == "manual"
                        and not cp.get("plan")
                        and not cp.get("prefix")
                        and "workspace.artifact" in catalog
                        and not cp.get("input_refs")
                        and len(outstanding_files(run.prompt, {})) >= 3
                    ):
                        system = DELIVERY_SYSTEM
                        cp["delivery_remaining"] = len(outstanding_files(run.prompt, cp))
                        cp["test_python"] = "sandbox.run" in catalog and any(
                            term in run.prompt.lower()
                            for term in ("sandbox", "اختبر", "test python", "run python")
                        )
                        baseline = next(
                            (x for x in cp.get("artifact_refs", []) if x["format"] in ("json", "csv")), None
                        )
                        data = (
                            conn.scalar(
                                select(artifacts.c.text).where(
                                    artifacts.c.run_id == run.id,
                                    artifacts.c.owner == run.owner,
                                    artifacts.c.id == baseline["id"],
                                )
                            )
                            if baseline
                            else ""
                        )
                        context = delivery_context(
                            context,
                            cp,
                            data or "",
                            min(self.contexts.limit, remaining - len(system.encode()) - 256),
                        )
                    else:
                        context = self.contexts.fit(context, remaining - len(system.encode()) - 256)
                    overhead = len(system.encode()) + 96
                    target = 8192 if cp.get("stream_retry") else min(4096, max(900, remaining // 8))
                    output_limit = min(target, remaining - overhead - size(context))
                    reserve = overhead + size(context) + output_limit
                else:
                    context = self.contexts.fit(context, remaining)
                cp.pop("draft", None)
                emit(
                    conn,
                    run.owner,
                    run.id,
                    "context_built",
                    original_bytes=before,
                    bytes=size(context),
                    memory_count=len(context["memories"]),
                    turns=len(context["recent_turns"]),
                )
                cp["phase"] = "waiting_for_model"
                cp["decisions"] += 1
                self.budget.charge(cp, reserve)
                self.save(conn, run, cp)
        if pending:
            if action["tool"] != "sample.outbox":
                current = self.router.discover(action["tool"], owner=job[0])
                checked = self.router.prepare(job[0], action["tool"], action["arguments"], current)
                if (
                    checked["version"] != action["version"]
                    or checked["account"] != action["account"]
                    or fingerprint(current) != action.get("definition_hash")
                ):
                    raise ToolError("Approved tool definition or account changed")
            with transaction(self.engine) as conn:
                run = self.current(conn, job)
                if not run:
                    return False
                cp = dict(run.checkpoint)
                if self.resume_approval(conn, run, cp, catalog) != action:
                    raise ToolError("Approval changed before dispatch")
                if action["tool"] != "sample.outbox":
                    conn.execute(
                        update(approvals)
                        .where(approvals.c.id == cp["pending"]["id"], approvals.c.owner == run.owner)
                        .values(state="consumed")
                    )
                    cp["external_inflight"] = True
                self.save(conn, run, cp)
                emit(
                    conn,
                    run.owner,
                    run.id,
                    "tool_started",
                    tool=action["tool"],
                    invocation_id=action.get("invocation_id"),
                )
            return self.execute(job, action)
        if group:
            return self.execute_parallel(job, group, catalog)
        if reserve:
            try:
                adapter = self.metered_model(job, cp)
            except ToolError:
                if cp.get("backups"):
                    return self.recover_stream(
                        job, cp, InterruptedDecision("unavailable", 0), reserve, output_limit
                    )
                raise
            adapter.switch_on_limit = bool(cp.get("backups"))
            prefix = cp.get("prefix", "")
            latest = ""
            last = 0.0

            def publish(text):
                nonlocal last, latest
                latest = text
                if time.monotonic() - last < 0.09:
                    return
                with transaction(self.engine) as conn:
                    active = self.current(conn, job)
                    if not active:
                        raise ToolError("Turn stopped")
                    self.save(conn, active, {**cp, "draft": append_suffix(prefix, text)})
                last = time.monotonic()

            adapter.on_text = publish
            with self.pipeline.span(Hook.MODEL, job[1], adapter.model):
                try:
                    decision, used = adapter.decide(
                        context,
                        output_limit=output_limit,
                        usage_fallback=reserve,
                        **({"system": system} if system != SYSTEM else {}),
                    )
                except InterruptedDecision as exc:
                    return self.recover_stream(job, cp, exc, reserve, output_limit, latest)
                except (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError):
                    if not cp.get("backups"):
                        raise
                    return self.recover_stream(
                        job, cp, InterruptedDecision("disconnected", reserve), reserve, output_limit, latest
                    )
                except httpx.HTTPStatusError as exc:
                    if not cp.get("backups") or exc.response.status_code not in {402, 429, 503}:
                        raise
                    return self.recover_stream(
                        job, cp, InterruptedDecision("quota", 0), reserve, output_limit, latest
                    )
            if prefix:
                if decision.kind != "finish" or not decision.answer.strip():
                    raise ToolError("Continuation must contain answer text only")
                decision.answer = append_suffix(prefix, decision.answer)
                cp.pop("prefix", None)
            cp.pop("stream_retry", None)
        else:
            with self.pipeline.span(Hook.MODEL, job[1]):
                decision, used = self.model.decide(context)
        if type(used) is not int or used < 0:
            raise ToolError("Model reported invalid token usage")
        cp["phase"] = "running"
        self.budget.charge(cp, used - reserve)
        with transaction(self.engine) as conn:
            run = self.current(conn, job)
            if not run:
                return False
            self.save(conn, run, cp)
            if reserve:
                emit(
                    conn,
                    run.owner,
                    run.id,
                    "model_decision",
                    model=adapter.model,
                    decision=decision.kind,
                    charged_tokens=used,
                    remaining=max(0, self.budget.remaining(cp)),
                )
            if cp["tokens"] > self.budget.tokens or cp["cost"] > self.budget.dollars + 1e-9:
                reason = (
                    "Run token budget exceeded"
                    if cp["tokens"] > self.budget.tokens
                    else "Run cost budget exceeded"
                )
                finish(conn, run, "failed", error=reason)
                return False
        return self.decide(job, cp, catalog, decision)

    def recover_stream(self, job, cp, error, reserve, limit, partial=""):
        # A partial decision must never reach tool dispatch.
        with transaction(self.engine) as conn:
            run = self.current(conn, job)
            if not run:
                return False
            self.budget.charge(cp, error.tokens - reserve)
            cp["phase"] = "running"
            capacity = cp["decisions"] < MAX_DECISIONS and self.budget.remaining(cp) > 0
            chain = cp.get("backups", [])
            if chain and partial and error.reason in {"length", "disconnected", "quota"}:
                cp["prefix"] = append_suffix(cp.get("prefix", ""), partial)
            allowed = self.profile.models
            previous = cp.get("route") or cp.get("model")
            candidates = [
                name
                for name in chain
                if name != previous
                and name not in cp.get("spent_models", [])
                and (allowed is None or name in allowed)
            ]
            if error.reason == "quota":
                candidates.sort(key=lambda name: split_id(name)[0] == split_id(previous)[0])
            switch = capacity and bool(candidates)
            retry = switch or (
                capacity and not chain and not cp.get("stream_retry") and error.reason != "quota"
            )
            if switch:
                cp.setdefault("spent_models", []).append(previous)
                cp["route"] = candidates[0]
                emit(
                    conn,
                    run.owner,
                    run.id,
                    "model_switched",
                    previous=previous,
                    model=cp["route"],
                    reason=error.reason,
                    preserved_characters=len(cp.get("prefix", "")),
                )
            emit(
                conn,
                run.owner,
                run.id,
                "stream_interrupted",
                reason=error.reason,
                output_limit=limit,
                charged_tokens=error.tokens,
                retrying=retry,
            )
            if retry:
                cp["stream_retry"] = True
                cp["failures"] = [
                    *cp.get("failures", [])[-4:],
                    dict(
                        tool="model",
                        error="Continue the unfinished answer from its last character."
                        if cp.get("prefix")
                        else "Invalid model response. Emit one valid JSON decision without extra keys. Use at most six plan steps with objective and depends_on."
                        if error.reason.startswith("invalid_")
                        else "Previous response was cut short. Return a complete concise JSON decision. Keep code compact.",
                    ),
                ]
            self.save(conn, run, cp)
            if not retry:
                finish(
                    conn,
                    run,
                    "partially_completed" if cp.get("prefix") else "failed",
                    result=cp.get("prefix"),
                    error=(
                        str(error) + ". No more eligible backup models or run budget remaining."
                        if chain
                        else str(error) + ". Try requesting a shorter answer or split the task."
                    ),
                )
            return retry

    def prepare(self, job, item, definition):
        action = self.router.prepare(job[0], item.tool, item.arguments, definition)
        action["step"] = item.step
        if item.tool == "workspace.observation":
            action["run_id"] = job[1]
        return action

    def stage_parallel(self, cp, decision, catalog, owner):
        self.profile.check_group(decision.kind)
        delegate = decision.kind == "delegate"
        items = decision.delegates if delegate else decision.calls
        if not cp.get("plan") or len(items) < 2:
            raise ToolError("Parallel execution requires at least two independent plan steps")
        validate_steps(cp, [item.step for item in items], MAX_STEPS)
        seen = set(cp.get("confirmed_calls", []))
        for item in items:
            if delegate:
                item.tools = [canonical(t, catalog) for t in item.tools]
            else:
                item.tool = canonical(item.tool, catalog)
                if item.tool in {projects.SEARCH, "web.search", "models.search"}:
                    key = projects.signature(item.tool, item.arguments, item.step)
                    if key in seen:
                        raise ToolError("Search already requested. Reuse the existing observation.")
                    seen.add(key)
            tools = item.tools if delegate else [item.tool]
            required = cp["plan"][item.step].get("required_tools")
            if required and (not tools or not set(tools) <= set(required)):
                raise ToolError("Parallel task requires a different tool")
            if any(
                tool not in catalog
                or not self.router.read_only(owner, tool)
                or (delegate and tool == "workspace.observation")
                for tool in tools
            ):
                raise ToolError("Parallel actions must use authorized read-only tools")
        if delegate:
            reserved = sum(task.tokens for task in items)
            if reserved + 1800 > self.budget.remaining(cp):
                raise ToolError("Delegation exceeds the remaining parent budget")
            self.budget.charge(cp, reserved)
        cp["parallel"] = {
            "kind": decision.kind,
            "items": [dict(item.model_dump(), invocation_id=uid()) for item in items],
            "done": [],
        }

    @staticmethod
    def check_catalog(cp, source):
        import re

        evidence = {s["id"]: s for s in cp.get("evidence", []) if s.get("tool") == "models.search"}
        if not evidence:
            return
        try:
            rows = json.loads(source)["models"]
            if not isinstance(rows, list) or not rows:
                raise ValueError
            seen = set()
            for item in rows:
                sid = item["src"]
                if sid in seen or sid not in evidence:
                    raise ValueError
                seen.add(sid)
                text = evidence[sid]["passage"]
                params = float(text.split("B ")[0])
                license_tag = text.split("license:")[1].split()[0]
                match = re.search(r"ctx=(\d+)", text)
                ctx = int(match[1]) if match else None
                if item["params_B"] != params or item["license"] != license_tag or item["ctx"] != ctx:
                    raise ToolError(
                        f"Fix {sid}: params_B={params}, license={license_tag}, ctx={json.dumps(ctx)}. Check every row against sources."
                    )
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            raise ToolError(
                "Expected JSON models array, unique src like S1, numeric params_B, license and ctx per row"
            ) from None
        cp["checked_sources"] = sorted(seen)

    def check_python(self, job, cp, title, source):
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError) as exc:
            raise ToolError("Correct Python syntax: " + str(exc)[:140]) from None
        checks = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "self_test"]
        if (
            len(checks) != 1
            or len({ast.dump(n.test) for n in ast.walk(checks[0]) if isinstance(n, ast.Assert)}) < 3
        ):
            raise ToolError("Include def self_test() with 3 different assertions calling the implementation.")
        code = "__name__='candidate'\n" + source + "\nself_test()\nprint('RELAY_CHECKS_OK')"
        tool = "sandbox.run"
        definition = self.router.discover(tool, owner=job[0])
        attempt = self.router.prepare(job[0], tool, {"language": "python", "code": code}, definition)
        with self.pipeline.span(Hook.TOOL, job[1], tool):
            result = self.router.execute(job[0], attempt)
        if result.get("exit_code") != 0 or not result["stdout"].rstrip().endswith("RELAY_CHECKS_OK"):
            raise ToolError("Python test did not complete; correct self_test and retry")
        cp.setdefault("python_checks", []).append(
            {"title": title, "sha256": hashlib.sha256(source.encode()).hexdigest()}
        )

    def decide(self, job, cp, catalog, decision):
        kind, tool = decision.kind, decision.tool
        found = None
        error = None
        if kind == "plan":
            if any(t not in catalog for step in decision.plan for t in step.required_tools):
                raise ToolError("Plan requires unavailable tools")
            if cp.get("plan") and cp.get("plan_pending"):
                error = "Plan already saved. Execute a ready step with kind call and a numeric step index."
                cp["corrections"] = cp.get("corrections", 0) + 1
                cp["failures"] = [*cp.get("failures", [])[-4:], dict(tool="plan", error=error)]
            else:
                with self.pipeline.span(Hook.PLAN, job[1]):
                    revise_plan(cp, decision)
                cp["plan_pending"] = True
        if kind in {"batch", "delegate"}:
            ready = ready_steps(cp)
            items = decision.calls if kind == "batch" else decision.delegates
            requested = [item.step for item in items]
            if (
                len(requested) < 2
                or len(set(requested)) != len(requested)
                or not set(requested) <= set(ready)
            ):
                if len(ready) == 1:
                    guidance = f"Only step {ready[0]} is ready. Use one call with step={ready[0]}, not batch or delegate."
                elif ready:
                    guidance = f"Use distinct ready indices from {ready} or one call for one ready step."
                elif cp.get("plan"):
                    guidance = "All steps completed. Verify the observations and finish."
                else:
                    guidance = "Create a plan before parallel work, or use a single call without step."
                error = "Parallel group not executed. " + guidance
                cp["parallel_corrections"] = cp.get("parallel_corrections", 0) + 1
                cp["failures"] = [*cp.get("failures", [])[-4:], dict(tool=kind, error=error)]
            else:
                self.stage_parallel(cp, decision, catalog, job[0])
                cp["phase"] = "waiting_for_tool"
        if kind in {"discover", "call"}:
            try:
                found = discover(self.router, job[0], catalog, cp, tool)
                tool = decision.tool = found.name
                cp.update(selected=tool, definition=found.definition)
                if kind == "discover":
                    cp["discovery_streak"] = cp.get("discovery_streak", 0) + 1
                    if cp["discovery_streak"] > 1 and (found.cached or cp["discovery_streak"] > 3):
                        raise ToolError(
                            "Tool schema already available. Use kind call with concrete arguments matching "
                            "definition, or finish from confirmed results."
                        )
                if kind == "call":
                    if tool == "workspace.artifact" and cp.get("plan"):
                        title = decision.arguments.get("title")
                        if (
                            isinstance(title, str)
                            and title
                            and "." in title
                            and decision.step not in ready_steps(cp)
                        ):
                            matches = [i for i in ready_steps(cp) if title in cp["plan"][i]["objective"]]
                            if len(matches) == 1:
                                decision.step = matches[0]
                    if tool == "workspace.observation" and decision.step is None and cp.get("plan"):
                        if cp.get("page_reads", 0) >= 4:
                            raise ToolError(
                                "Stored page read limit reached. Continue with available evidence."
                            )
                    else:
                        if decision.step is None and cp.get("plan"):
                            ready = ready_steps(cp)
                            candidates = [
                                i
                                for i in ready
                                if not cp["plan"][i].get("required_tools")
                                or tool in cp["plan"][i]["required_tools"]
                            ]
                            if len(candidates) == 1:
                                decision.step = candidates[0]
                            elif ready:
                                raise ToolError(
                                    f"Missing step for {tool}. Include a zero-based step from {candidates} "
                                    "matching the objective. Do not repeat discovery."
                                )
                        validate_steps(cp, [decision.step], MAX_STEPS)
                    if decision.step is not None:
                        required = cp["plan"][decision.step].get("required_tools")
                        if required and tool not in required:
                            raise ToolError("Task requires a different tool")
                    if (
                        cp.get("delivery_remaining") is not None
                        and tool in {"web.search", "models.search"}
                        and cp.get("evidence")
                        and MAX_STEPS - len(cp["steps"]) + cp.get("inherited_reads", 0)
                        <= cp["delivery_remaining"]
                    ):
                        raise ToolError(
                            "Search already completed. Remaining calls are reserved for requested files."
                        )
                    if tool == projects.PYTHON and cp.get("project"):
                        project = cp["project"]
                        cell = decision.arguments.get("code")
                        if not isinstance(cell, str) or decision.arguments.get("language") != "python":
                            raise ToolError("Expected a Python cell")
                        project["draft"] = cell[
                            : projects.local_argument_schema(tool)["properties"]["code"]["maxLength"]
                        ]
                        decision.arguments["code"] = projects.append_cell(project, cell, decision.step)
                    action = self.prepare(job, decision, found.definition)
                    if tool == projects.PYTHON and cp.get("project"):
                        action["project_check"] = cp["project"]["phases"][decision.step] == "check"
                    action["definition_hash"] = fingerprint(found.definition)
                    action["invocation_id"] = uid()
                    if tool == "workspace.observation" and not any(
                        s.get("observation_id") == action["arguments"]["id"]
                        for s in cp["steps"] + cp.get("input_refs", []) + cp.get("chapters", [])
                    ):
                        raise ToolError("Use an exact observation_id from this run's steps as id.")
                    signature = projects.signature(tool, action["arguments"], decision.step)
                    if signature in cp.get("confirmed_calls", []):
                        cp["duplicate_streak"] = cp.get("duplicate_streak", 0) + 1
                        raise ToolError("Duplicate action already confirmed. Use its observation.")
                    cp.pop("duplicate_streak", None)
                    action["signature"] = signature
                    if (
                        tool == "workspace.artifact"
                        and action["arguments"]["title"].lower().endswith(".json")
                        and "test_python" in cp
                    ):
                        self.check_catalog(cp, action["arguments"]["text"])
                    if (
                        tool == "workspace.artifact"
                        and "sandbox.run" in catalog
                        and cp.get("test_python")
                        and action["arguments"]["title"].lower().endswith(".py")
                    ):
                        cp["python_draft"] = action["arguments"]["text"][:7200]
                        self.check_python(job, cp, action["arguments"]["title"], action["arguments"]["text"])
                        cp.pop("python_draft", None)
            except ToolError as exc:
                if transient(exc):
                    raise
                error = (
                    str(exc)
                    if found
                    else "Unknown, unavailable or unauthorized tool. Use the current catalog."
                )
                cp["corrections"] = cp.get("corrections", 0) + 1
                if not found:
                    cp.pop("selected", None)
                    cp.pop("definition", None)
                cp["failures"] = [
                    *cp.get("failures", [])[-4:],
                    dict(tool=found.name if found else "unavailable", error=error),
                ]
        with transaction(self.engine) as conn:
            run = self.current(conn, job)
            if not run:
                return False
            self.save(conn, run, cp)
            if found and (kind == "discover" or not found.cached):
                emit(
                    conn,
                    run.owner,
                    run.id,
                    "tool_discovered",
                    tool=tool,
                    cached=found.cached,
                    version=found.definition["version"][:80],
                )
            if error:
                emit(
                    conn,
                    run.owner,
                    run.id,
                    "tool_rejected",
                    reason=error,
                    tool=found.name if found else kind,
                    code="parallel_steps"
                    if kind in {"batch", "delegate"}
                    else "validation"
                    if found
                    else "discovery",
                )
                counter = "parallel_corrections" if kind in {"batch", "delegate"} else "corrections"
                if cp[counter] > int(os.getenv("RELAY_MAX_CORRECTIONS", "2")):
                    finish(conn, run, "failed", error=error)
                    return False
                return True
            if kind == "plan":
                emit(
                    conn,
                    run.owner,
                    run.id,
                    "plan_saved",
                    objectives=[step["objective"] for step in cp["plan"]],
                )
                return True
            if kind == "clarify":
                if not decision.answer.strip():
                    raise ToolError("Missing clarification question")
                cp.update(question=decision.answer[:1000], paused_at=now(), was_running=True)
                self.save(conn, run, cp)
                finish(conn, run, "waiting_user")
                return False
            if kind == "finish":
                missing = outstanding_files(run.prompt, cp)
                unfinished = len(cp.get("plan", [])) != len(cp.get("completed_plan_steps", []))
                if not decision.answer.strip():
                    raise ToolError("Model returned no result")
                with self.pipeline.span(Hook.VERIFY, run.id):
                    problem = (
                        "Save missing files with workspace.artifact: " + ", ".join(missing)
                        if missing
                        else "Run cannot complete with unverified plan steps. Execute ready steps or revise unfinished objectives."
                        if unfinished
                        else verify(cp, decision.answer)
                    )
                if problem:
                    cp["repairs"] = cp.get("repairs", 0) + 1
                    cp["failures"] = [*cp.get("failures", [])[-4:], dict(tool="verification", error=problem)]
                    self.save(conn, run, cp)
                    emit(
                        conn, run.owner, run.id, "verification_failed", reason=problem, attempt=cp["repairs"]
                    )
                    if cp["repairs"] > int(os.getenv("RELAY_MAX_CORRECTIONS", "2")):
                        finish(conn, run, "failed", error=problem)
                        return False
                    return True
                link_claims(cp, decision.answer)
                self.save(conn, run, cp)
                gaps = cp.get("research", {}).get("gaps", [])
                if {"deep-research", "academic"}.intersection(cp["skills"]) and gaps:
                    emit(conn, run.owner, run.id, "research_incomplete", reason=" · ".join(gaps))
                    finish(conn, run, "partially_completed", result=decision.answer, error=" · ".join(gaps))
                else:
                    emit(
                        conn,
                        run.owner,
                        run.id,
                        "verified",
                        source_count=len(cp.get("evidence", [])),
                        files=len(cp.get("artifact_refs", [])),
                    )
                    finish(conn, run, "completed", result=decision.answer)
                return False
            if kind == "discover":
                return True
            if kind in {"batch", "delegate"}:
                emit(
                    conn, run.owner, run.id, "parallel_started", mode=kind, count=len(cp["parallel"]["items"])
                )
                return True
            cp["phase"] = "waiting_for_tool"
            self.save(conn, run, cp)
            if self.router.needs_approval(run.owner, tool):
                identifier = uid()
                conn.execute(
                    approvals.insert().values(
                        id=identifier,
                        owner=run.owner,
                        run_id=run.id,
                        action=action,
                        fingerprint=fingerprint(action),
                        state="pending",
                        created=now(),
                    )
                )
                cp["pending"] = {"id": identifier, "action": action}
                self.save(conn, run, cp)
                finish(conn, run, "waiting_approval", activity={"tool": tool})
                return False
            emit(
                conn,
                run.owner,
                run.id,
                "tool_started",
                tool=tool,
                invocation_id=action["invocation_id"],
                input_fields=list(action["arguments"])[:20],
            )
        return self.execute(job, action)

    def record_failure(self, conn, run, cp, tool, step, message):
        cp.pop("plan_pending", None)
        cp.pop("discovery_streak", None)
        failure = {"tool": tool, "step": step, "error": message[:240]}
        cp["failures"] = [*cp.get("failures", [])[-5:], failure]
        emit(conn, run.owner, run.id, "tool_failed", tool=tool)

    def record_outcome(self, conn, run, cp, tool, step, outcome, invocation_id=None):
        cp.pop("plan_pending", None)
        cp.pop("duplicate_streak", None)
        cp.pop("discovery_streak", None)
        invocation_id = invocation_id or uid()
        sources = collect(cp, tool, outcome, run.prompt, invocation_id)
        if cp.get("evidence"):
            cp["research"] = research_notes(run.prompt, cp["evidence"])
        if sources:
            emit(conn, run.owner, run.id, "search_sources", filtered=True, sources=sources)
        if tool == "web.search" and outcome["results"]:
            outcome = [{k: v for k, v in entry.items() if k != "url"} for entry in outcome["results"]]
        if tool == "workspace.observation":
            record = {"tool": tool, "result": outcome}
        else:
            record = save_observation(conn, run, tool, outcome)
        record["invocation_id"] = invocation_id or uid()
        if step is not None:
            record["step"] = step
            if not any(name in cp["plan"][step]["objective"] for name in outstanding_files(run.prompt, cp)):
                cp["completed_plan_steps"] = [*cp.get("completed_plan_steps", []), step]
        cp.pop("corrections", None)
        cp.pop("parallel_corrections", None)
        if tool == "workspace.observation" and step is None and cp.get("plan"):
            cp["page_reads"] = cp.get("page_reads", 0) + 1
            cp["current_page"] = record
        else:
            cp["steps"] = [*cp["steps"], record]
            cp.pop("current_page", None)
        emit(
            conn,
            run.owner,
            run.id,
            "tool_succeeded",
            tool=tool,
            invocation_id=record["invocation_id"],
            output_type=type(outcome).__name__,
            stored="observation_id" in record,
            **({"items": len(outcome)} if isinstance(outcome, list) else {}),
        )

    def artifact(self, conn, run, title, content):
        identifier = uid()
        conn.execute(
            artifacts.insert().values(
                id=identifier, owner=run.owner, run_id=run.id, title=title[:120], text=content, created=now()
            )
        )
        ref = persist(conn, run, identifier, title[:120], content)
        emit(conn, run.owner, run.id, "artifact_created", **ref)
        return ref

    def execute(self, job, action):
        tool, step = action["tool"], action.get("step")
        try:
            self.check_active(job)
            with self.pipeline.span(Hook.TOOL, job[1], tool):
                outcome = self.router.execute(job[0], action)
                if (
                    tool == projects.PYTHON
                    and action.get("project_check")
                    and not outcome.get("stdout", "").strip()
                ):
                    raise ToolError(
                        "Isolated Python failed: no output. Run the tests and print the measurements."
                    )
        except ToolError as exc:
            guest_failure = (
                tool == "sandbox.run" and local_wasi() and str(exc).startswith("Isolated Python failed:")
            )
            if (step is None and tool != "workspace.observation") or not (
                guest_failure or self.router.read_only(job[0], tool)
            ):
                raise
            with transaction(self.engine) as conn:
                run = self.current(conn, job)
                if not run:
                    return False
                cp = dict(run.checkpoint)
                if guest_failure:
                    cp["corrections"] = cp.get("corrections", 0) + 1
                    if cp["corrections"] > int(os.getenv("RELAY_MAX_CORRECTIONS", "2")):
                        raise
                self.record_failure(conn, run, cp, tool, step, str(exc))
                cp.pop("selected", None)
                cp.pop("definition", None)
                self.save(conn, run, cp)
            return True
        with transaction(self.engine) as conn:
            run = self.current(conn, job)
            if not run:
                return False
            if tool == "sample.outbox":
                conn.execute(
                    update(approvals)
                    .where(approvals.c.id == run.checkpoint["pending"]["id"], approvals.c.owner == run.owner)
                    .values(state="consumed")
                )
            if tool in {"workspace.artifact", "sample.outbox"}:
                args = action["arguments"]
                title = args.get("title") or f"Fictional outbox to {args['to']}"
                outcome["file"] = self.artifact(conn, run, title, args["text"])
                outcome["artifact_id"] = outcome["file"]["id"]
                if title.lower().endswith(".json") and run.checkpoint.get("checked_sources"):
                    emit(
                        conn,
                        run.owner,
                        run.id,
                        "sources_checked",
                        sources=run.checkpoint["checked_sources"],
                        fields=["params_B", "license", "ctx"],
                    )
                if tool == "workspace.artifact" and any(
                    x["sha256"] == outcome["file"]["sha256"] for x in run.checkpoint.get("python_checks", [])
                ):
                    emit(
                        conn,
                        run.owner,
                        run.id,
                        "python_tests_passed",
                        title=title,
                        sha256=outcome["file"]["sha256"],
                        tool="sandbox.run",
                    )
            if tool == "sandbox.run":
                if project := run.checkpoint.get("project"):
                    project["source"] = action["arguments"]["code"]
                    project.pop("draft", None)
                    if project["phases"][step] == "check":
                        project["stdout"] = outcome["stdout"]
                        outcome["files"].extend(
                            [
                                {"title": "experiment.py", "text": project["source"]},
                                {"title": "results.txt", "text": project["stdout"]},
                            ]
                        )
                outcome["artifacts"] = [
                    self.artifact(conn, run, item["title"], item["text"]) for item in outcome.pop("files")
                ]
            cp = dict(run.checkpoint)
            if tool in {"workspace.artifact", "sample.outbox", "sandbox.run"}:
                cp.setdefault("artifact_refs", []).extend(
                    [outcome["file"]] if "file" in outcome else outcome["artifacts"]
                )
            if action.get("signature"):
                cp.setdefault("confirmed_calls", []).append(action["signature"])
            if not self.router.read_only(job[0], tool):
                cp["writes"] = True
            self.record_outcome(conn, run, cp, tool, step, outcome, action.get("invocation_id"))
            for field in ("pending", "external_inflight", "selected", "definition"):
                cp.pop(field, None)
            self.save(conn, run, cp)
        return True

    def execute_parallel(self, job, group, catalog):
        self.profile.check_group(group["kind"])
        delegate = group["kind"] == "delegate"
        remaining = [(index, item) for index, item in enumerate(group["items"]) if index not in group["done"]]
        if delegate:
            with transaction(self.engine) as conn:
                run = self.current(conn, job)
                if not run:
                    return False
                cp = dict(run.checkpoint)
                if group.get("started"):
                    for _, item in remaining:
                        self.record_failure(
                            conn,
                            run,
                            cp,
                            "delegate." + item["role"],
                            item["step"],
                            "Delegation was interrupted; its token reservation was retained",
                        )
                    cp.pop("parallel")
                    self.save(conn, run, cp)
                    return True
                cp["parallel"]["started"] = True
                self.save(conn, run, cp)

        def dispatch(item):
            try:
                self.check_active(job)
                if delegate:
                    delegate_engine = self.delegation
                    if isinstance(self.model, CompatibleModel):
                        delegate_engine = DelegationEngine(
                            self.metered_model(job, cp), self.router, self.contexts
                        )
                    return delegate_engine.run(job[0], item, catalog, lambda: self.check_active(job)), None
                tool = item["tool"]
                if tool not in catalog or not self.router.read_only(job[0], tool):
                    raise ToolError("Parallel read is no longer authorized")
                local = {}
                definition = discover(self.router, job[0], catalog, local, tool, read_only=True).definition
                item["definition"] = definition
                action = self.router.prepare(job[0], tool, item["arguments"], definition)
                if tool == "workspace.observation":
                    action["run_id"] = job[1]
                return read_with_retry(self.router, job[0], action, lambda: self.check_active(job)), None
            except (ToolError, httpx.HTTPError, ValueError, KeyError, TypeError):
                return None, "Parallel action could not be confirmed"

        for index, (outcome, failure) in parallel(remaining, dispatch):
            item = group["items"][index]
            tool = "delegate." + item["role"] if delegate else item["tool"]
            with transaction(self.engine) as conn:
                run = self.current(conn, job)
                if not run:
                    return False
                cp = dict(run.checkpoint)
                if failure:
                    self.record_failure(conn, run, cp, tool, item["step"], failure)
                else:
                    if delegate:
                        self.budget.charge(cp, outcome["tokens"] - item["tokens"])
                    if "definition" in item:
                        cp.setdefault("discoveries", {})[tool] = item["definition"]
                    if not delegate and tool in {projects.SEARCH, "web.search", "models.search"}:
                        cp.setdefault("confirmed_calls", []).append(
                            projects.signature(tool, item["arguments"], item["step"])
                        )
                    self.record_outcome(conn, run, cp, tool, item["step"], outcome, item.get("invocation_id"))
                cp["parallel"]["done"].append(index)
                if len(cp["parallel"]["done"]) == len(group["items"]):
                    cp.pop("parallel")
                self.save(conn, run, cp)
        return True

    def tick(self):
        schedule_due(self.engine)
        job = claim(self.engine)
        if job:
            self.process(job)
        return job is not None


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    worker = Worker(make_engine())
    logger.info("Relay worker started")
    next_cleanup = 0.0
    stopping = False

    def stop(*args):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    while not stopping:
        try:
            if time.monotonic() >= next_cleanup:
                purge_expired(worker.engine)
                next_cleanup = time.monotonic() + 60
            acted = worker.tick()
        except Exception:
            logger.error("Worker encountered an unexpected error; database lease will allow recovery")
            acted = False
        if not acted:
            time.sleep(1)


if __name__ == "__main__":
    main()
