import pytest
from alembic import command
from alembic.config import Config

from relay.api import create_app
from relay.db import make_engine


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    url = "sqlite:///" + (tmp_path / "relay.db").as_posix()
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("RELAY_MODEL_MODE", "demo")
    monkeypatch.setenv("RELAY_SECURE_COOKIE", "0")
    command.upgrade(Config("alembic.ini"), "head")
    engine = make_engine(url)
    app = create_app(engine, static=False)
    yield engine, app
    engine.dispose()
