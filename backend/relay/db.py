import os
import time
import uuid
from contextlib import contextmanager

from sqlalchemy import (
    Column,
    Float,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
)

from .schema_v1 import (  # noqa: F401  -- public table re-exports
    approvals,
    artifacts,
    connections,
    events,
    memories,
    metadata,
    rate_limits,
    runs,
    schedules,
    sessions,
    triggers,
    users,
)


def uid():
    return str(uuid.uuid4())


def now():
    return time.time()


def make_engine(url=None):
    engine = create_engine(url or os.getenv("DATABASE_URL", "sqlite:///relay.db"), pool_pre_ping=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def configure(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=10000")
            connection.execute("PRAGMA journal_mode=WAL")

    return engine


@contextmanager
def transaction(engine):
    with engine.connect() as conn:
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


# Keep the v1 migration's metadata immutable.

observation_metadata = MetaData()
observations = Table(
    "run_observations",
    observation_metadata,
    Column("id", String(36), primary_key=True),
    Column("owner", String(36), nullable=False),
    Column("run_id", String(36), nullable=False),
    Column("payload", Text, nullable=False),
    Column("created", Float, nullable=False),
)


files = Table(
    "artifact_files",
    observation_metadata,
    Column("id", String(36), primary_key=True),
    Column("owner", String(36), nullable=False),
    Column("format", String(12), nullable=False),
    Column("version", Integer, nullable=False),
    Column("sha256", String(64), nullable=False),
    Column("payload", LargeBinary, nullable=False),
)
