from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

metadata = MetaData()


def owned(name, *columns):
    return Table(
        name, metadata, Column("id", String(36), primary_key=True),
        Column("owner", String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False),
        *columns,
    )


users = Table(
    "users", metadata, Column("id", String(36), primary_key=True),
    Column("email", String(254), nullable=False, unique=True),
    Column("password", Text, nullable=False),
)
sessions = owned("sessions", Column("digest", String(64), nullable=False, unique=True), Column("expires", Float, nullable=False))
runs = owned(
    "runs", Column("prompt", Text, nullable=False), Column("state", String(24), nullable=False, index=True),
    Column("origin", String(20), nullable=False), Column("scope", JSON, nullable=False),
    Column("created", Float, nullable=False), Column("available", Float, nullable=False),
    Column("lease_until", Float, nullable=False), Column("lease", String(36)),
    Column("attempts", Integer, nullable=False), Column("checkpoint", JSON, nullable=False),
    Column("result", Text), Column("error", Text), Column("request_key", String(128)),
    UniqueConstraint("owner", "request_key"),
)
events = owned(
    "run_events", Column("run_id", String(36), ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("kind", String(32), nullable=False), Column("detail", JSON, nullable=False), Column("created", Float, nullable=False),
)
memories = owned(
    "memories", Column("kind", String(20), nullable=False), Column("text", Text, nullable=False),
    Column("fingerprint", String(64), nullable=False), Column("source", String(100), nullable=False),
    Column("created", Float, nullable=False), Column("expires", Float), UniqueConstraint("owner", "fingerprint"),
)
approvals = owned(
    "approvals", Column("run_id", String(36), ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("action", JSON, nullable=False), Column("fingerprint", String(64), nullable=False),
    Column("state", String(20), nullable=False), Column("created", Float, nullable=False),
)
schedules = owned(
    "schedules", Column("prompt", Text, nullable=False), Column("scope", JSON, nullable=False),
    Column("cron", String(120)), Column("next_at", Float, nullable=False, index=True),
    Column("enabled", Boolean, nullable=False),
)
triggers = owned(
    "triggers", Column("topic", String(80), nullable=False), Column("prompt", Text, nullable=False),
    Column("scope", JSON, nullable=False), Column("enabled", Boolean, nullable=False), UniqueConstraint("owner", "topic"),
)
artifacts = owned(
    "artifacts", Column("run_id", String(36), ForeignKey("runs.id", ondelete="CASCADE"), nullable=False, index=True),
    Column("title", String(120), nullable=False), Column("text", Text, nullable=False), Column("created", Float, nullable=False),
)
rate_limits = Table(
    "rate_limits", metadata, Column("key", String(64), primary_key=True),
    Column("bucket", Integer, primary_key=True), Column("count", Integer, nullable=False),
)


connections = owned(
    "connections", Column("app", String(30), nullable=False),
    Column("account", String(100), nullable=False, unique=True), UniqueConstraint("owner", "app"),
)

