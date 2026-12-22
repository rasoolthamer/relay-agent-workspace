import hashlib
import json
import re

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .db import events, memories, now, runs, uid, users
from .privacy import SECRET, sanitize


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def fingerprint(value):
    return digest(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    )


def row(conn, table, owner, identifier, lock=False):
    query = select(table).where(table.c.owner == owner, table.c.id == identifier)
    return conn.execute(query.with_for_update() if lock else query).mappings().first()


def lock_owner(conn, owner):
    conn.execute(select(users.c.id).where(users.c.id == owner).with_for_update()).one()


def emit(conn, owner, run_id, kind, **detail):
    conn.execute(
        events.insert().values(
            id=uid(), owner=owner, run_id=run_id, kind=kind, detail=sanitize(detail), created=now()
        )
    )


def enqueue(
    conn,
    owner,
    prompt,
    origin="manual",
    scope=(),
    key=None,
    parent=None,
    model=None,
    use_memory=True,
    backups=(),
    document=None,
    engineering=False,
):
    import hashlib

    digest = hashlib.sha256(document.encode()).hexdigest() if document else None
    if key:
        existing = (
            conn.execute(select(runs).where(runs.c.owner == owner, runs.c.request_key == key))
            .mappings()
            .first()
        )
        if existing:
            if existing.checkpoint.get("engineering",False)!=engineering:raise ValueError("Different run mode")
            if existing.checkpoint.get("document_hash") != digest:
                raise ValueError("Request key belongs to another document")
            if origin != "event" and (
                existing.prompt,
                existing.scope,
                existing.origin,
                existing.checkpoint.get("parent"),
                existing.checkpoint.get("model"),
                existing.checkpoint.get("use_memory", True),
                existing.checkpoint.get("backups", []),
            ) != (prompt, list(scope), origin, parent, model, use_memory, list(backups)):
                raise ValueError("Request key already belongs to different inputs")
            return existing.id
    identifier = uid()
    previous = row(conn, runs, owner, parent) if parent else None
    thread = previous.checkpoint.get("thread", parent) if previous else identifier
    timestamp = now()
    refs = []
    if document:
        from .db import observations

        ref = uid()
        conn.execute(
            observations.insert().values(
                id=ref, run_id=identifier, owner=owner, payload=document, created=timestamp
            )
        )
        refs.append(
            dict(
                tool="input.document",
                observation_id=ref,
                location="observations",
                offloaded=len(document.encode()),
                result={"untrusted_preview": document[:300]},
                retrieve="workspace.observation(id,offset,query)",
            )
        )
    conn.execute(
        runs.insert().values(
            id=identifier,
            owner=owner,
            prompt=prompt,
            state="queued",
            origin=origin,
            scope=list(scope),
            request_key=key,
            created=timestamp,
            available=timestamp,
            lease_until=0,
            attempts=0,
            checkpoint={
                "use_memory": use_memory,
                "backups": list(backups),
                "thread": thread,
                "steps": [],
                "input_refs": refs,
                "document_hash": digest,
                "engineering":engineering,
                "tokens": 0,
                "decisions": 0,
                "cost": 0.0,
                "parent": parent,
                "model": model,
            },
        )
    )
    emit(conn, owner, identifier, "queued", origin=origin)
    return identifier


def remember(conn, owner, text, kind, source, days=None):
    text = " ".join(text.split())
    if not text:
        raise ValueError("Memory is empty")
    if SECRET.search(text) or re.search(
        r"(?i)\b(password|api.?key|bearer|secret|access token)\s*[:=]|\bsk-[a-zA-Z0-9_-]{12,}", text
    ):
        raise ValueError("Memory resembles a credential")
    key = digest(kind + ":" + text.casefold())
    timestamp = now()
    values = {
        "text": text,
        "source": source,
        "created": timestamp,
        "expires": timestamp + days * 86400 if days else None,
    }
    factory = sqlite_insert if conn.dialect.name == "sqlite" else pg_insert
    statement = factory(memories).values(id=uid(), owner=owner, kind=kind, fingerprint=key, **values)
    statement = statement.on_conflict_do_update(
        index_elements=[memories.c.owner, memories.c.fingerprint],
        set_=values,
    ).returning(memories.c.id)
    return conn.execute(statement).scalar_one()


def active_memories(owner):
    return select(memories).where(
        memories.c.owner == owner, or_(memories.c.expires.is_(None), memories.c.expires > now())
    )


def recall(conn, owner, query):
    tokens = set(re.findall(r"\w{3,}", query.casefold())) - {
        "what",
        "about",
        "please",
        "recall",
        "remember",
        "the",
    }
    candidates = conn.execute(
        active_memories(owner).order_by(memories.c.created.desc()).limit(100)
    ).mappings()
    candidates = list(candidates)
    scored = []
    for item in candidates:
        words = set(re.findall(r"\w{3,}", item.text.casefold()))
        matches = len(tokens & words)
        stems = {w.removesuffix("s") for w in tokens}
        overlap = len(stems & {w.removesuffix("s") for w in words})
        matches += overlap / max(1, len(words))
        if matches or not tokens:
            recency = 1 / (1 + (now() - item.created) / 86400)
            scored.append((matches + recency, item.id, item))
    return [item.text[:500] for _, _, item in sorted(scored, reverse=True)[:5]]
