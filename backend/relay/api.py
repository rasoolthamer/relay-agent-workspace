import asyncio
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from croniter import croniter
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from .db import (
    approvals,
    artifacts,
    connections,
    events,
    files,
    make_engine,
    memories,
    now,
    observations,
    rate_limits,
    runs,
    schedules,
    sessions,
    transaction,
    triggers,
    uid,
    users,
)
from .harness import Budget, observation_page
from .model import available_models, model_catalog, validate_model
from .runtime import TERMINAL, control, expire_approval, project
from .search_quality import visible_events
from .store import active_memories, digest, emit, enqueue, lock_owner, remember, row
from .tools import APPS, BACKGROUND, ToolError, ToolRouter
from .worker import finish, next_time


class ControlInput(BaseModel):
    operation: Literal["pause", "resume", "retry", "fork"]
    answer: str | None = Field(default=None, max_length=4000)


PASSWORDS = PasswordHasher()
DUMMY_HASH = PASSWORDS.hash("relay-constant-time-password-verification")
COOKIE = "relay_session"


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=128)


class RunInput(BaseModel):
    prompt: str = Field(min_length=1, max_length=6000)


class ManualRunInput(RunInput):
    engineering: bool = False
    document: str | None = Field(default=None, min_length=1, max_length=2000000)
    use_memory: bool = True
    backups: list[str] = Field(default_factory=list, max_length=12)
    model: str | None = Field(default=None, max_length=160)
    parent_id: str | None = Field(default=None, max_length=36)


class ScheduleInput(RunInput):
    cron: str | None = Field(default=None, max_length=120)
    delay_seconds: int | None = Field(default=None, ge=1, le=31_536_000)
    scope: list[str] = Field(default_factory=list, max_length=10)


class TriggerInput(RunInput):
    topic: str = Field(pattern=r"^[a-z][a-z0-9._-]{1,79}$")
    scope: list[str] = Field(default_factory=list, max_length=10)


class DecisionInput(BaseModel):
    approve: bool


class MemoryInput(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    kind: Literal["semantic", "episodic", "procedural"] = "semantic"
    days: int | None = Field(default=None, ge=1, le=3650)


def create_app(engine=None, static=True):
    engine = engine if engine is not None else make_engine()
    router = ToolRouter(engine)
    app = FastAPI(title="Relay", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)
    secure = os.getenv("RELAY_SECURE_COOKIE", "0") == "1"

    @app.middleware("http")
    async def response_boundaries(request, call_next):
        if request.url.path.startswith("/api/") and request.method in {"POST", "PATCH", "PUT", "DELETE"}:
            if request.headers.get("x-relay-request") != "1" and request.url.path != "/api/events/ingest":
                return Response("Missing request header", status_code=403)
            length = request.headers.get("content-length")
            if length and (not length.isdecimal() or int(length) > 65536):
                return Response("Request body too large", status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def limit(key, maximum):
        bucket = int(now()) // 60
        factory = sqlite_insert if engine.dialect.name == "sqlite" else pg_insert
        statement = factory(rate_limits).values(key=digest(key), bucket=bucket, count=1)
        with transaction(engine) as conn:
            count = conn.execute(
                statement.on_conflict_do_update(
                    index_elements=[rate_limits.c.key, rate_limits.c.bucket],
                    set_={"count": rate_limits.c.count + 1},
                ).returning(rate_limits.c.count)
            ).scalar_one()
        if count > maximum:
            raise HTTPException(429, "Rate limit reached. Try again in a minute.")

    def identity(request: Request):
        token = request.cookies.get(COOKIE, "")
        with engine.connect() as conn:
            value = (
                conn.execute(
                    select(users.c.id, users.c.email)
                    .join(sessions, sessions.c.owner == users.c.id)
                    .where(sessions.c.digest == digest(token), sessions.c.expires > now())
                )
                .mappings()
                .first()
            )
        if not value:
            raise HTTPException(401, "Sign in to continue")
        return value

    def auth(data, request, response, register):
        ip = request.client.host if request.client else "unknown"
        limit("auth:" + ip, 12)
        email = data.email.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            raise HTTPException(422, "Enter a valid email")
        if register:
            owner = uid()
            try:
                encoded = PASSWORDS.hash(data.password)
                with transaction(engine) as conn:
                    conn.execute(users.insert().values(id=owner, email=email, password=encoded))
            except IntegrityError:
                raise HTTPException(409, "Email is already registered") from None
        else:
            with engine.connect() as conn:
                account = conn.execute(select(users).where(users.c.email == email)).mappings().first()
            try:
                PASSWORDS.verify(account.password if account else DUMMY_HASH, data.password)
            except VerificationError:
                raise HTTPException(401, "Invalid email or password") from None
            if not account:
                raise HTTPException(401, "Invalid email or password")
            owner = account.id
        token = secrets.token_urlsafe(32)
        previous = request.cookies.get(COOKIE)
        with transaction(engine) as conn:
            if previous:
                conn.execute(
                    delete(sessions).where(sessions.c.digest == digest(previous), sessions.c.owner == owner)
                )
            conn.execute(
                sessions.insert().values(id=uid(), owner=owner, digest=digest(token), expires=now() + 604800)
            )
        response.set_cookie(COOKIE, token, max_age=604800, httponly=True, secure=secure, samesite="lax")
        return {"id": owner, "email": email}

    @app.get("/api/health")
    def health():
        with engine.connect() as conn:
            conn.execute(select(1))
        return {"status": "ok"}

    @app.post("/api/auth/register", status_code=201)
    def register(data: Credentials, request: Request, response: Response):
        return auth(data, request, response, True)

    @app.post("/api/auth/login")
    def login(data: Credentials, request: Request, response: Response):
        return auth(data, request, response, False)

    def coding_enabled():
        return os.name == "nt" and os.getenv("RELAY_WINDOWS_CODING") == "1" and not router.demo

    @app.get("/api/me")
    def me(user=Depends(identity)):
        return {
            **user,
            "engineering": coding_enabled(),
            "mode": "demo" if router.demo else "compatible",
            "composio": bool(router.key),
        }

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, user=Depends(identity)):
        with transaction(engine) as conn:
            conn.execute(
                delete(sessions).where(
                    sessions.c.owner == user.id, sessions.c.digest == digest(request.cookies[COOKIE])
                )
            )
        response.delete_cookie(COOKIE, secure=secure, httponly=True, samesite="lax")
        return {"signed_out": True}

    def shape_run(item):
        return {
            k: item[k] for k in ("id", "prompt", "state", "origin", "created", "result", "error", "attempts")
        } | {
            "runtime": project(item),
            "parent": item.checkpoint.get("parent"),
            "model": item.checkpoint.get("route") or item.checkpoint.get("model"),
            "draft": (item.checkpoint.get("draft") or item.checkpoint.get("prefix"))
            if item.state == "running"
            else None,
            "tokens": item.checkpoint["tokens"],
            "cost": item.checkpoint.get("cost", 0),
        }

    def list_owned(table, owner, order, maximum=100):
        with engine.connect() as conn:
            rows = conn.execute(
                select(table).where(table.c.owner == owner).order_by(order).limit(maximum)
            ).mappings()
            return [{k: v for k, v in item.items() if k != "owner"} for item in rows]

    @app.get("/api/metrics")
    def metrics(user=Depends(identity)):
        with engine.connect() as conn:
            states = dict(
                conn.execute(
                    select(runs.c.state, func.count()).where(runs.c.owner == user.id).group_by(runs.c.state)
                ).all()
            )
            counters = dict(
                conn.execute(
                    select(events.c.kind, func.count())
                    .where(events.c.owner == user.id)
                    .group_by(events.c.kind)
                ).all()
            )
            sampled = (
                conn.execute(
                    select(runs.c.checkpoint)
                    .where(runs.c.owner == user.id)
                    .order_by(runs.c.created.desc())
                    .limit(100)
                )
                .scalars()
                .all()
            )
        return {
            "states": states,
            "events": counters,
            "recent": {
                "runs": len(sampled),
                "tokens": sum(c.get("tokens", 0) for c in sampled),
                "estimated_cost": sum(c.get("cost", 0) for c in sampled),
                "decisions": sum(c.get("decisions", 0) for c in sampled),
            },
        }

    @app.get("/api/usage")
    def usage(model: str, user=Depends(identity)):
        stamp = now()
        midnight = datetime.fromtimestamp(stamp, ZoneInfo("America/Los_Angeles")).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        start = midnight.timestamp()
        minute = stamp - 60
        daily = requests = tokens = reports = 0
        limited = False
        with engine.connect() as conn:
            records = conn.execute(
                select(events.c.kind, events.c.created, events.c.detail).where(
                    events.c.owner == user.id,
                    events.c.created >= min(start, minute),
                    events.c.kind.in_(("model_request", "model_input", "model_limited")),
                    events.c.detail["model"].as_string() == model,
                )
            )
            for kind, created, detail in records:
                if kind == "model_request":
                    daily += created >= start
                    requests += created >= minute
                elif created >= minute:
                    if kind == "model_limited":
                        limited = True
                    elif detail.get("tokens") is not None:
                        tokens += detail["tokens"]
                        reports += 1
        return {
            "daily": daily,
            "requests": requests,
            "tokens": tokens if reports >= requests else None,
            "limited": limited,
            "reset": (midnight + timedelta(days=1)).timestamp(),
            "budget": Budget.from_env().remaining({"tokens": 0, "model": model}),
        }

    @app.get("/api/model-catalog")
    def list_model_catalog(user=Depends(identity)):
        return model_catalog()

    @app.get("/api/models")
    def models(user=Depends(identity)):
        return available_models()

    @app.get("/api/chats")
    def chats(user=Depends(identity)):
        with engine.connect() as conn:
            parent = runs.c.checkpoint["parent"].as_string()
            parents = select(parent).where(runs.c.owner == user.id, parent.is_not(None))
            return [
                shape_run(item)
                for item in conn.execute(
                    select(runs)
                    .where(runs.c.owner == user.id, runs.c.id.not_in(parents))
                    .order_by(runs.c.created.desc())
                    .limit(100)
                ).mappings()
            ]

    @app.get("/api/chats/{identifier}")
    def history(identifier: str, user=Depends(identity)):
        with engine.connect() as conn:
            turns: list[dict] = []
            item = row(conn, runs, user.id, identifier)
            if not item:
                raise HTTPException(404, "Chat not found")
            while item.checkpoint.get("parent") and len(turns) < 100:
                item = row(conn, runs, user.id, item.checkpoint["parent"])
                if not item:
                    break
                turns.append(shape_run(item))
            return turns[::-1]

    @app.get("/api/runs")
    def list_runs(user=Depends(identity)):
        with engine.connect() as conn:
            return [
                shape_run(item)
                for item in conn.execute(
                    select(runs).where(runs.c.owner == user.id).order_by(runs.c.created.desc()).limit(100)
                ).mappings()
            ]

    @app.post("/api/runs", status_code=202)
    def create_run(
        data: ManualRunInput,
        user=Depends(identity),
        idempotency_key: str | None = Header(default=None, max_length=64),
    ):
        limit("runs:" + user.id, 20)
        if not data.prompt.strip():
            raise HTTPException(422, "Enter a task")
        if data.engineering:
            if not coding_enabled() or not data.model or data.document or data.backups:
                raise HTTPException(
                    422, "Select one available model, without backups, on a coding-enabled worker."
                )
        if data.backups:
            allowed = {
                m["id"]
                for p in model_catalog()["providers"]
                for m in p["models"]
                if m["available"] and m["tier"] in {"free", "local", "quota"} and m["id"] != "demo"
            }
            if (
                not data.model
                or data.model in data.backups
                or len(set(data.backups)) != len(data.backups)
                or not set(data.backups) <= allowed
            ):
                raise HTTPException(422, "Refresh the backup model selection")
        if data.model and not validate_model(data.model):
            raise HTTPException(422, "Model unavailable")
        try:
            with transaction(engine) as conn:
                lock_owner(conn, user.id)
                if data.parent_id:
                    parent = row(conn, runs, user.id, data.parent_id)
                    if not parent or parent.state not in TERMINAL:
                        raise HTTPException(404, "Parent turn unavailable")
                key = "manual:" + idempotency_key if idempotency_key else None
                identifier = enqueue(
                    conn,
                    user.id,
                    data.prompt.strip(),
                    key=key,
                    parent=data.parent_id,
                    model=data.model or None,
                    use_memory=data.use_memory,
                    backups=data.backups,
                    document=data.document,
                    engineering=data.engineering,
                )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"id": identifier}

    def snapshot(owner, identifier):
        with engine.connect() as conn:
            item = row(conn, runs, owner, identifier)
            if not item:
                return None
            activity = conn.execute(
                select(events.c.id, events.c.kind, events.c.detail, events.c.created)
                .where(events.c.owner == owner, events.c.run_id == identifier)
                .order_by(events.c.created, events.c.id)
            ).mappings()
            timeline = visible_events(activity, item.prompt, item.result)
            for seq, event in enumerate(timeline, 1):
                event.update(
                    sequence=seq,
                    run_id=item.id,
                    trace_id=item.id.replace("-", ""),
                    correlation_id=item.id,
                    thread_id=item.checkpoint.get("thread", item.id),
                )
            return {"run": shape_run(item), "events": timeline}

    @app.get("/api/runs/{identifier}")
    def get_run(identifier: str, user=Depends(identity)):
        item = snapshot(user.id, identifier)
        if not item:
            raise HTTPException(404, "Run not found")
        return item

    @app.get("/api/runs/{identifier}/observations/{observation_id}")
    def read_observation(
        identifier: str,
        observation_id: str,
        offset: int = 0,
        query: str | None = None,
        user=Depends(identity),
    ):
        if not 0 <= offset <= 16777216 or (query and len(query) > 200):
            raise HTTPException(422, "Invalid observation offset")
        with engine.connect() as conn:
            try:
                page = observation_page(conn, user.id, identifier, observation_id, offset, query)
            except ToolError as exc:
                raise HTTPException(422, str(exc)) from None
        if page is None:
            raise HTTPException(404, "Observation not found")
        return page

    @app.get("/api/mcp/tools")
    def list_mcp_tools(user=Depends(identity)):
        return router.mcp.catalog(user.id)

    @app.get("/api/runs/{identifier}/stream")
    async def stream(identifier: str, request: Request, user=Depends(identity)):
        if not await run_in_threadpool(snapshot, user.id, identifier):
            raise HTTPException(404, "Run not found")
        limit_key = "stream:" + user.id
        await run_in_threadpool(limit, limit_key, 30)

        async def send():
            previous = None
            for index in range(400):
                if await request.is_disconnected():
                    break
                item = await run_in_threadpool(snapshot, user.id, identifier)
                if item is None:
                    break
                if item != previous:
                    yield (
                        "id: "
                        + str(len(item["events"]))
                        + "-"
                        + str(item["run"]["runtime"]["version"])
                        + "\ndata: "
                        + json.dumps(item, ensure_ascii=False)
                        + "\n\n"
                    )
                    previous = item
                elif index % 10 == 0:
                    yield ": keepalive\n\n"
                if item["run"]["state"] in TERMINAL:
                    break
                await asyncio.sleep(0.15 if item["run"]["state"] == "running" else 0.75)

        return StreamingResponse(send(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    @app.post("/api/runs/{identifier}/control")
    def run_control(identifier: str, data: ControlInput, user=Depends(identity)):
        limit("control:" + user.id, 30)
        try:
            with transaction(engine) as conn:
                lock_owner(conn, user.id)
                item = row(conn, runs, user.id, identifier, lock=True)
                if not item:
                    raise HTTPException(404, "Run not found")
                return {"id": control(conn, item, data.operation, data.answer)}
        except ToolError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/runs/{identifier}/cancel")
    def cancel(identifier: str, user=Depends(identity)):
        with transaction(engine) as conn:
            run = row(conn, runs, user.id, identifier, lock=True)
            if not run:
                raise HTTPException(404, "Run not found")
            if run.state in TERMINAL or run.checkpoint.get("external_inflight"):
                raise HTTPException(409, "Run cannot be cancelled in its current state")
            conn.execute(
                update(approvals)
                .where(
                    approvals.c.owner == user.id,
                    approvals.c.run_id == run.id,
                    approvals.c.state.in_(["pending", "approved"]),
                )
                .values(state="cancelled")
            )
            finish(conn, run, "cancelled")
        return {"state": "cancelled"}

    @app.get("/api/approvals")
    def list_approvals(user=Depends(identity)):
        values = list_owned(approvals, user.id, approvals.c.created.desc())
        return [{k: v for k, v in value.items() if k != "fingerprint"} for value in values]

    @app.post("/api/approvals/{identifier}")
    def resolve(identifier: str, decision: DecisionInput, user=Depends(identity)):
        with transaction(engine) as conn:
            approval = row(conn, approvals, user.id, identifier)
            if not approval:
                raise HTTPException(404, "Approval not found")
            run = row(conn, runs, user.id, approval.run_id, lock=True)
            approval = row(conn, approvals, user.id, identifier, lock=True)
            if run.state != "waiting_approval" or approval.state != "pending":
                raise HTTPException(409, "Approval already resolved")
            if expire_approval(conn, run, approval):
                return Response(
                    status_code=409, content='{"detail":"Approval expired"}', media_type="application/json"
                )
            state = "approved" if decision.approve else "denied"
            conn.execute(
                update(approvals)
                .where(approvals.c.id == identifier, approvals.c.owner == user.id)
                .values(state=state)
            )
            emit(conn, user.id, run.id, state, tool=approval.action["tool"])
            if decision.approve:
                conn.execute(
                    update(runs)
                    .where(runs.c.id == run.id, runs.c.owner == user.id)
                    .values(state="queued", available=now(), attempts=0)
                )
            else:
                finish(conn, run, "denied")
        return {"state": state}

    @app.get("/api/memories")
    def list_memories(user=Depends(identity)):
        with engine.connect() as conn:
            return [
                dict(item)
                for item in conn.execute(
                    active_memories(user.id).order_by(memories.c.created.desc()).limit(100)
                ).mappings()
            ]

    @app.post("/api/memories", status_code=201)
    def create_memory(data: MemoryInput, user=Depends(identity)):
        limit("memories:" + user.id, 20)
        try:
            with transaction(engine) as conn:
                lock_owner(conn, user.id)
                return {"id": remember(conn, user.id, data.text, data.kind, "user", data.days)}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    def remove(table, owner, identifier):
        with transaction(engine) as conn:
            result = conn.execute(delete(table).where(table.c.owner == owner, table.c.id == identifier))
            if not result.rowcount:
                raise HTTPException(404, "Record not found")
        return {"deleted": True}

    @app.put("/api/memories/{identifier}")
    def correct_memory(identifier: str, data: MemoryInput, user=Depends(identity)):
        try:
            with transaction(engine) as conn:
                lock_owner(conn, user.id)
                prior = row(conn, memories, user.id, identifier, lock=True)
                if not prior:
                    raise HTTPException(404, "Memory not found")
                replacement = remember(
                    conn, user.id, data.text, data.kind, "correction:" + identifier, data.days
                )
                if replacement != identifier:
                    conn.execute(
                        delete(memories).where(memories.c.owner == user.id, memories.c.id == identifier)
                    )
                return {"id": replacement}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.delete("/api/memories/{identifier}")
    def delete_memory(identifier: str, user=Depends(identity)):
        return remove(memories, user.id, identifier)

    def background_scope(scope):
        allowed = set(router.catalog(scope, "schedule"))
        if not set(scope) <= BACKGROUND & allowed:
            raise HTTPException(422, "Background scope includes a disallowed tool")
        return sorted(set(scope))

    @app.get("/api/background-tools")
    def background_tools(user=Depends(identity)):
        return router.catalog(BACKGROUND, "schedule")

    @app.get("/api/schedules")
    def list_schedules(user=Depends(identity)):
        return list_owned(schedules, user.id, schedules.c.next_at)

    @app.post("/api/schedules", status_code=201)
    def create_schedule(data: ScheduleInput, user=Depends(identity)):
        limit("automation:" + user.id, 15)
        if not data.prompt.strip() or bool(data.cron) == bool(data.delay_seconds):
            raise HTTPException(422, "Provide a task and exactly one UTC cron or delay")
        current = now()
        if data.cron:
            if len(data.cron.split()) != 5 or not croniter.is_valid(data.cron):
                raise HTTPException(422, "Use a five-field UTC cron expression")
            fire_at = next_time(data.cron, current)
        else:
            fire_at = current + data.delay_seconds
        scope = background_scope(data.scope)
        identifier = uid()
        with transaction(engine) as conn:
            lock_owner(conn, user.id)
            count = conn.execute(
                select(func.count())
                .select_from(schedules)
                .where(schedules.c.owner == user.id, schedules.c.enabled.is_(True))
            ).scalar_one()
            if count >= 20:
                raise HTTPException(409, "Active schedule limit reached")
            conn.execute(
                schedules.insert().values(
                    id=identifier,
                    owner=user.id,
                    prompt=data.prompt.strip(),
                    scope=scope,
                    cron=data.cron,
                    next_at=fire_at,
                    enabled=True,
                )
            )
        return {"id": identifier, "next_at": fire_at}

    @app.delete("/api/schedules/{identifier}")
    def delete_schedule(identifier: str, user=Depends(identity)):
        return remove(schedules, user.id, identifier)

    @app.get("/api/triggers")
    def list_triggers(user=Depends(identity)):
        return list_owned(triggers, user.id, triggers.c.topic)

    @app.post("/api/triggers", status_code=201)
    def create_trigger(data: TriggerInput, user=Depends(identity)):
        limit("automation:" + user.id, 15)
        if not data.prompt.strip() or not os.getenv("RELAY_WEBHOOK_SECRET"):
            raise HTTPException(422, "Webhook configuration and a task are required")
        scope = background_scope(data.scope)
        identifier = uid()
        try:
            with transaction(engine) as conn:
                lock_owner(conn, user.id)
                count = conn.execute(
                    select(func.count()).select_from(triggers).where(triggers.c.owner == user.id)
                ).scalar_one()
                if count >= 20:
                    raise HTTPException(409, "Trigger limit reached")
                conn.execute(
                    triggers.insert().values(
                        id=identifier,
                        owner=user.id,
                        topic=data.topic,
                        prompt=data.prompt.strip(),
                        scope=scope,
                        enabled=True,
                    )
                )
        except IntegrityError:
            raise HTTPException(409, "This topic already has a trigger") from None
        return {"id": identifier}

    @app.delete("/api/triggers/{identifier}")
    def delete_trigger(identifier: str, user=Depends(identity)):
        return remove(triggers, user.id, identifier)

    @app.post("/api/events/ingest", status_code=202)
    async def ingest(
        request: Request,
        x_relay_timestamp: str = Header(default=""),
        x_relay_signature: str = Header(default=""),
    ):
        secret = os.getenv("RELAY_WEBHOOK_SECRET")
        if not secret:
            raise HTTPException(503, "Webhook ingestion is disabled")
        if not re.fullmatch(r"\d{1,12}", x_relay_timestamp) or abs(now() - int(x_relay_timestamp)) > 300:
            raise HTTPException(401, "Invalid event timestamp")
        content = bytearray()
        async for chunk in request.stream():
            content.extend(chunk)
            if len(content) > 8192:
                raise HTTPException(413, "Event body too large")
        signature = hmac.new(
            secret.encode(), x_relay_timestamp.encode() + b"." + content, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, x_relay_signature):
            raise HTTPException(401, "Invalid event signature")
        try:
            data = json.loads(content)
            owner, topic, delivery = (data[name] for name in ("owner", "topic", "id"))
            if any(
                not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,80}", value)
                for value in (owner, topic, delivery)
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise HTTPException(422, "Invalid event envelope") from None

        def dispatch():
            limit("events:" + owner, 30)
            with transaction(engine) as conn:
                trigger = (
                    conn.execute(
                        select(triggers)
                        .where(
                            triggers.c.owner == owner, triggers.c.topic == topic, triggers.c.enabled.is_(True)
                        )
                        .with_for_update()
                    )
                    .mappings()
                    .first()
                )
                if not trigger:
                    return {"matched": False}
                return {
                    "matched": True,
                    "id": enqueue(
                        conn,
                        owner,
                        trigger.prompt,
                        "event",
                        trigger.scope,
                        "event:" + digest(topic + ":" + delivery),
                    ),
                }

        return await run_in_threadpool(dispatch)

    @app.get("/api/artifacts")
    def list_artifacts(user=Depends(identity)):
        items = list_owned(artifacts, user.id, artifacts.c.created.desc())
        with engine.connect() as conn:
            rows = conn.execute(
                select(
                    files.c.id,
                    files.c.format,
                    files.c.version,
                    files.c.sha256,
                    func.length(files.c.payload).label("size"),
                ).where(files.c.owner == user.id, files.c.id.in_([x["id"] for x in items]))
            ).mappings()
            metadata = {x["id"]: dict(x) for x in rows}
        for item in items:
            meta = metadata.get(item["id"])
            item.update(meta or {"format": "txt", "version": 1, "size": len(item["text"].encode())})
            item.update(
                content_type=mimetypes.guess_type("file." + item["format"])[0] or "application/octet-stream",
                validation="validated" if meta else "legacy_text",
                download_url="/api/artifacts/" + item["id"] + "/download",
            )
        return items

    @app.get("/api/runs/{identifier}/project.zip")
    def download_project(identifier: str, user=Depends(identity)):
        import io
        import zipfile

        from fastapi.responses import Response

        with engine.connect() as conn:
            run = row(conn, runs, user.id, identifier)
            if not run or run.state != "completed" or not run.checkpoint.get("engineering"):
                raise HTTPException(404, "Project unavailable")
            from .coding import FILES

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
                for name, body in run.checkpoint["coding"]["files"].items():
                    if name in (*FILES, "results.json", "requirements.txt"):
                        archive.writestr(name, body)
            return Response(
                buf.getvalue(),
                media_type="application/zip",
                headers={"Content-Disposition": "attachment; filename=project.zip"},
            )

    @app.get("/api/artifacts/{identifier}/download")
    def download(identifier: str, user=Depends(identity)):
        with engine.connect() as conn:
            artifact = row(conn, artifacts, user.id, identifier)
            if not artifact:
                raise HTTPException(404, "File not found")
            file = row(conn, files, user.id, identifier)
        payload = bytes(file.payload) if file else artifact.text.encode()
        digest = hashlib.sha256(payload).hexdigest()
        if file and not hmac.compare_digest(digest, file.sha256):
            raise HTTPException(409, "File integrity check failed")
        ext = file.format if file else "txt"
        return Response(
            payload,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="relay-{artifact.id}.{ext}"',
                "X-Content-SHA256": digest,
                "Cache-Control": "private, no-store",
            },
        )

    @app.get("/api/apps")
    def list_apps(user=Depends(identity)):
        linked = {item["app"] for item in list_owned(connections, user.id, connections.c.app)}
        return [
            {
                "name": app_name,
                "linked": app_name in linked,
                "enabled": bool(
                    router.key
                    and os.getenv("COMPOSIO_VERIFIED_OAUTH") == "1"
                    and os.getenv("COMPOSIO_AUTH_" + app_name.upper())
                ),
            }
            for app_name in APPS
        ]

    @app.post("/api/apps/{app_name}/link")
    def link_app(app_name: str, user=Depends(identity)):
        limit("oauth:" + user.id, 10)
        try:
            return {"url": router.link(user.id, app_name)}
        except (ToolError, httpx.HTTPError):
            raise HTTPException(502, "Could not start verified sign-in with this app") from None

    @app.get("/api/oauth/verify")
    def verify_oauth(session_uri: str, user=Depends(identity)):
        limit("oauth:" + user.id, 10)
        try:
            name, account = router.complete(user.id, session_uri)
            with transaction(engine) as conn:
                lock_owner(conn, user.id)
                conn.execute(
                    delete(connections).where(connections.c.owner == user.id, connections.c.app == name)
                )
                conn.execute(connections.insert().values(id=uid(), owner=user.id, app=name, account=account))
        except (ToolError, httpx.HTTPError, IntegrityError):
            raise HTTPException(400, "Could not verify the connected account") from None
        return RedirectResponse("/?view=apps", status_code=303)

    @app.delete("/api/apps/{app_name}")
    def unlink_app(app_name: str, user=Depends(identity)):
        with transaction(engine) as conn:
            lock_owner(conn, user.id)
            record = (
                conn.execute(
                    select(connections).where(connections.c.owner == user.id, connections.c.app == app_name)
                )
                .mappings()
                .first()
            )
            if not record:
                raise HTTPException(404, "Connection not found")
        try:
            router.request("POST", f"/connected_accounts/{record.account}/revoke")
        except (ToolError, httpx.HTTPError):
            raise HTTPException(502, "Could not revoke provider access") from None
        return remove(connections, user.id, record.id)

    @app.get("/api/export")
    def export(user=Depends(identity)):
        tables = [runs, events, memories, approvals, schedules, triggers, artifacts, observations]
        with engine.connect() as conn:
            return {
                "account": dict(user),
                "records": {
                    table.name: [
                        {k: v for k, v in item.items() if k not in {"lease", "owner"}}
                        for item in conn.execute(select(table).where(table.c.owner == user.id)).mappings()
                    ]
                    for table in tables
                },
            }

    @app.delete("/api/me")
    def delete_account(request: Request, response: Response, user=Depends(identity)):
        with transaction(engine) as conn:
            lock_owner(conn, user.id)
            if conn.execute(select(connections.c.id).where(connections.c.owner == user.id).limit(1)).first():
                raise HTTPException(409, "Disconnect linked apps before deleting the workspace")
            conn.execute(delete(users).where(users.c.id == user.id))
        response.delete_cookie(COOKIE, secure=secure, httponly=True, samesite="lax")
        return {"deleted": True}

    static_dir = Path(os.getenv("RELAY_STATIC_DIR", "../frontend/dist"))
    if static and static_dir.is_dir():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="workspace")
    return app


app = create_app()
